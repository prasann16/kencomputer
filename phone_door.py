"""The phone door: the Ken phone app talking to the Ken on this computer, instead of a Ken in the cloud.

The phone app speaks to a website's door: /app/ken/<path> is passed on to Ken's own API, the rest of /app/ is the site
(who you are, is your computer ready). This is that door, on this computer, for one person's own phones:

- Off until it's switched on in Settings → Phone. Its listener is on 127.0.0.1 only; phones reach it through
  `tailscale serve` (HTTPS inside their own Tailscale network), never the open internet. Funnel (Tailscale's way of
  putting a port on the internet) on this door shuts it.
- A phone gets in by pairing once: a code shown on this computer's screen, good for ten minutes, one use, dead after
  five wrong tries. Each phone gets its own token; only its SHA-256 is kept (phones.json, this user only). Ken's own
  web token never leaves this computer.
- It is a list of what the phone app uses, not a pass-through. Anything that would leave a lasting way in (pairing
  another phone, the Telegram bot, the AI account, email and keys, importing agents, the browser tools, reading a file
  by path) stays on this computer and is refused here.
- A paired phone can still talk to Ken, and Ken can do anything on this computer: the list removes the quiet ways in,
  it does not make a lost phone safe. Remove the phone in Settings → Phone (its open connections are cut at once).
"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import platform
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Awaitable, Callable

import aiohttp
from aiohttp import web
from yarl import URL

log = logging.getLogger("ken.phone-door")

PORT = int(os.environ.get("KEN_PHONE_PORT", "7778"))
PAIR_S = 10 * 60               # how long a pairing code lasts
PAIR_TRIES = 5                 # wrong codes before it's dead
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L
TOKEN_LIFE_S = 90 * 24 * 3600  # a phone pairs again after this long
TOKEN_IDLE_S = 30 * 24 * 3600  # or after this long unused
FAILS_PER_MIN = 10             # wrong tokens or codes from one place before it has to wait
MAX_SOCKETS = 8                # open live connections per phone
MAX_UPLOADS = 6                # uploads at once per phone
CHECK_S = 180                  # how often the door looks at Tailscale again
SEEN_WRITE_S = 60              # "last seen" is written at most this often

SEG = r"[^/]+"
Q = True  # the token may ride in the URL (?token=): sockets, players and uploaders can't send headers
# What the phone app uses of Ken's API: (methods, path, token allowed in the URL). Everything else is refused.
ALLOWED: list[tuple[str, re.Pattern, bool]] = [(m, re.compile(p), q) for m, p, q in [
    ("GET", r"/api/events", Q),
    ("GET", r"/api/(meta|chats|today|library|models|limits|setup|connections|jobs|privacy|projects|tasks)", False),
    ("POST", r"/api/chats", False),
    ("GET", rf"/api/chats/{SEG}", False),
    ("GET PUT", rf"/api/chats/{SEG}/runtime", False),
    ("POST", rf"/api/chats/{SEG}/(open|warm|messages|stop|now|retry|reset|unclear)", False),
    ("GET", rf"/api/chats/{SEG}/preview/{SEG}", False),
    ("GET", rf"/api/chats/{SEG}/files/{SEG}", Q),
    ("POST", rf"/api/chats/{SEG}/files", Q),
    ("POST", rf"/api/chats/{SEG}/uploads", False),
    ("PUT", rf"/api/chats/{SEG}/uploads/{SEG}", Q),
    ("POST", rf"/api/chats/{SEG}/uploads/{SEG}/done", False),
    ("GET", r"/api/(file|poster|watching)", Q),
    ("POST", r"/api/voice(/ask|/remember|/done|/say)?", False),
    ("POST", r"/api/power", False),
    ("POST", r"/api/setup", False),  # only the actions in SETUP_ACTIONS (checked in the body)
    ("POST", rf"/api/approvals/{SEG}", False),
    ("GET", rf"/api/runs/{SEG}", False),
    ("POST", rf"/api/runs/{SEG}/stop", False),
    ("GET", rf"/api/canvas/{SEG}", False),
    ("PATCH DELETE", rf"/api/agents/{SEG}", False),
    ("PUT", rf"/api/agents/{SEG}/tools", False),
    ("GET", rf"/api/about/{SEG}", False),
    # Home, Projects and Tasks in the app: their projects to read (a page is changed by asking Ken, or on the Mac), and
    # their own to-do list to read, add to, tick and reword.
    ("GET", rf"/api/about/{SEG}/(projects|project-files|project-file)/.+", False),
    ("POST", r"/api/tasks/todos", False),
    ("PATCH DELETE", rf"/api/tasks/todos/{SEG}", False),
    ("PUT", rf"/api/about/{SEG}/context", False),
    ("GET PUT DELETE", rf"/api/about/{SEG}/memory/{SEG}", False),
    ("PATCH", rf"/api/jobs/{SEG}", False),
    ("GET PUT DELETE", rf"/api/skills/{SEG}", False),
    ("PUT", r"/api/privacy", False),
]]
# The app has buttons for these, so they get an answer in words; they are done on this computer only.
MAC_ONLY = re.compile(rf"/api/(setup|connections/{SEG}|agents/{SEG}/keys/{SEG}|agents/import|phone(/.*)?|phone-door|apps(/.*)?|open)")
MAC_ONLY_TEXT = "For safety, that can only be changed on your Mac, in the Ken app there."
SETUP_ACTIONS = {"use", "auto-credits", "skip-phone"}  # never signing an AI account in or out, or a key or token for one
UPLOADS = re.compile(rf"/api/chats/{SEG}/(files|uploads/{SEG})")
QUIET = re.compile(rf"/api/chats/{SEG}/(open|warm|messages|uploads.*|files)|/api/voice.*")  # everyday calls: not logged one by one
# What is passed on of a request and of an answer. Everything else is dropped and, where Ken needs it, made here.
PASS_UP = ("content-type", "content-length", "range", "if-range", "if-none-match", "if-modified-since", "accept", "x-ken-app")
PASS_DOWN = ("content-type", "content-length", "content-range", "accept-ranges", "etag", "last-modified", "cache-control",
             "content-disposition", "retry-after")


def _json(data: dict, status: int = 200) -> web.Response:
    return web.json_response(data, status=status)


def tailscale_cli() -> str:
    """Where Tailscale's command is, or "" when it isn't on this computer."""
    for path in (os.environ.get("KEN_TAILSCALE", ""), shutil.which("tailscale") or "",
                 "/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale"):
        if path and os.access(path, os.X_OK):
            return path
    return ""


async def tailscale(*args: str, timeout: float = 20) -> tuple[int, str]:
    """Run Tailscale's command: (exit code, what it printed). -1 when it isn't there or never answered."""
    cli = tailscale_cli()
    if not cli:
        return -1, ""
    try:
        # TAILSCALE_BE_CLI: the Mac app's own program answers as the command only from a terminal, or when told to.
        proc = await asyncio.create_subprocess_exec(cli, *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT, env={**os.environ, "TAILSCALE_BE_CLI": "1"})
    except OSError:
        return -1, ""
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, ""
    return proc.returncode or 0, out.decode("utf-8", "replace")


def on_the_internet(serve: dict, port: int) -> bool:
    """Whether this `tailscale serve status --json` puts the door's port on the internet (Funnel), on any name or port."""
    door = re.compile(rf"(127\.0\.0\.1|localhost|\[::1\]):{port}\b")
    funnelled: set[str] = set()   # "name:port" Funnel is on for
    to_door: set[str] = set()     # "name:port" (a web proxy) or ":port" (a plain forward) that lead to the door

    def walk(node: dict) -> None:
        funnelled.update(h for h, on in (node.get("AllowFunnel") or {}).items() if on)
        for hostport, site in (node.get("Web") or {}).items():
            if any(door.search(str((h or {}).get("Proxy", ""))) for h in ((site or {}).get("Handlers") or {}).values()):
                to_door.add(hostport)
        for tcp_port, tcp in (node.get("TCP") or {}).items():
            if door.search(str((tcp or {}).get("TCPForward", ""))):
                to_door.add(f":{tcp_port}")
        for value in node.values():  # newer Tailscale keeps more of the same shape inside (Foreground, Services)
            if isinstance(value, dict):
                walk(value)

    walk(serve)
    return any(f in to_door or f":{f.rsplit(':', 1)[-1]}" in to_door for f in funnelled)


class PhoneDoor:
    def __init__(self, home: Path, engine_port: int, notify: Callable[[str], Awaitable[None]] | None = None,
                 changed: Callable[[], None] | None = None, port: int | None = None) -> None:
        self.home, self.engine_port, self.port = home, engine_port, port or PORT
        self.notify, self.changed = notify, changed or (lambda: None)
        self.file, self.state_file = home / "phones.json", home / "phone-door.json"
        self.log_file = home / "logs" / "phone-door.log"
        self.runner: web.AppRunner | None = None
        self.session: aiohttp.ClientSession | None = None
        self.problem = ""            # why the door isn't open, in words for the app
        self.name = ""               # this computer's name inside Tailscale (prasanns-mac.tail1234.ts.net)
        self.owner = ""              # whose Tailscale network it is: the only login let through
        self.pairing: dict | None = None  # {"code", "until", "tries"}
        self.fails: dict[str, list[float]] = {}
        self.waits: dict[str, tuple[float, int]] = {}  # place → (until, how many times it had to wait)
        self.open: dict[str, set] = {}    # phone id → its open sockets and requests, cut when it's removed
        self.uploads: dict[str, int] = {}
        self.known_places: set[tuple[str, str]] = set()
        self._wrote = ""             # the phones file as this door last wrote or accepted it
        self._seen_written: dict[str, float] = {}
        self._phones: list[dict] = self._load()

    # ------------------------------------------------------------------ files
    def on(self) -> bool:
        try:
            return json.loads(self.state_file.read_text()).get("on") is True
        except (OSError, ValueError, AttributeError):
            return False

    def _keep(self, file: Path, text: str) -> None:
        tmp = file.with_suffix(".new")
        tmp.write_text(text)
        tmp.chmod(0o600)
        tmp.replace(file)

    def _load(self) -> list[dict]:
        """The paired phones. A missing, unreadable or odd file means no phones."""
        try:
            text = self.file.read_text()
            phones = json.loads(text)["phones"]
            if not isinstance(phones, list) or not all(
                    isinstance(p, dict) and isinstance(p.get("id"), str) and isinstance(p.get("hash"), str) and len(p["hash"]) == 64
                    and isinstance(p.get("paired"), (int, float)) and isinstance(p.get("seen"), (int, float)) for p in phones):
                raise ValueError("not a list of phones")
        except (OSError, ValueError, KeyError, TypeError):
            self._wrote = ""
            return []
        self._wrote = text
        return phones

    def _save(self) -> None:
        text = json.dumps({"phones": self._phones}, indent=1)
        self._keep(self.file, text)
        self._wrote = text

    def _untouched(self) -> bool:
        """Only this door writes the list of phones. If the file changed behind its back (something on this computer
        added a phone of its own), nothing in it is trusted: every phone is removed and the owner is told."""
        try:
            now = self.file.read_text()
        except OSError:
            now = ""
        if now == self._wrote or (not now and not self._phones):
            return True
        self.say("refused", "the list of phones was changed by something other than Ken: every phone removed")
        self._drop_all()
        self._tell("Ken's list of paired phones was changed by something other than Ken, so every phone was removed. Pair your phone again in Settings → Phone.")
        return False

    def say(self, what: str, detail: str = "") -> None:
        """One line in the log the owner can read. Never a token, a code or a query string."""
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            with self.log_file.open("a") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {what} {detail}".rstrip() + "\n")
            self.log_file.chmod(0o600)
        except OSError:
            pass

    def _tell(self, text: str) -> None:
        if self.notify:
            try:
                task = asyncio.ensure_future(self.notify(text))
            except RuntimeError:  # nothing running to send it with
                return
            task.add_done_callback(lambda t: t.cancelled() or t.exception())

    # ------------------------------------------------------------------ what Settings shows and does
    def address(self) -> str:
        return f"{self.name}:{self.port}" if self.name else ""

    def view(self) -> dict:
        self._expire()
        pairing = None
        if self.pairing and self.pairing["until"] > time.time():
            code = self.pairing["code"]
            link = f"kenapp://mac?at={self.address() or f'127.0.0.1:{self.port}'}&code={code}"
            pairing = {"code": f"{code[:4]}-{code[4:]}", "link": link, "qr": _qr(link), "until": int(self.pairing["until"])}
        return {"on": self.on(), "listening": self.runner is not None, "problem": self.problem, "address": self.address(),
                "tailscale": bool(tailscale_cli()), "pairing": pairing,
                "phones": [{"id": p["id"], "name": p.get("name", "Phone"), "paired": p["paired"], "seen": p["seen"],
                            "address": p.get("address", "")} for p in self._phones]}

    async def switch(self, on: bool) -> dict:
        """The one switch. Off also forgets every phone: turning it off is the way out when something looks wrong."""
        if on:
            self._keep(self.state_file, json.dumps({"on": True}))
            await self.start()
            if self.runner is None:  # it could not open: not left half on
                self.state_file.unlink(missing_ok=True)
        else:
            self.state_file.unlink(missing_ok=True)
            self.pairing = None
            self._drop_all()
            await self.stop()
            if tailscale_cli():
                await tailscale("serve", f"--https={self.port}", "off")
            self.problem = ""
            self.say("off", "the door was switched off and every phone forgotten")
        self.changed()
        return self.view()

    def pair(self) -> dict:
        """A new code on this computer's screen. Making one ends the one before."""
        if self.runner is None:
            raise ValueError(self.problem or "Turn this on first.")
        self.pairing = {"code": "".join(secrets.choice(CODE_ALPHABET) for _ in range(8)), "until": time.time() + PAIR_S, "tries": 0}
        self.changed()
        return self.view()

    def cancel_pairing(self) -> dict:
        self.pairing = None
        self.changed()
        return self.view()

    def remove(self, phone_id: str) -> dict:
        gone = [p for p in self._phones if p["id"] == phone_id]
        if gone:
            self._phones = [p for p in self._phones if p["id"] != phone_id]
            self._save()
            self._cut(phone_id)
            self.say("removed", gone[0].get("name", "Phone"))
            self.changed()
        return self.view()

    def remove_all(self) -> dict:
        self._drop_all()
        self.say("removed", "every phone")
        self.changed()
        return self.view()

    def _drop_all(self) -> None:
        ids = list(self.open)
        self._phones = []
        self._save()
        for phone_id in ids:
            self._cut(phone_id)

    def _cut(self, phone_id: str) -> None:
        for thing in list(self.open.pop(phone_id, ())):
            if isinstance(thing, web.WebSocketResponse):
                asyncio.ensure_future(thing.close(code=4401, message=b"removed"))
            else:
                thing.cancel()

    def _expire(self) -> None:
        now = time.time()
        old = [p for p in self._phones if now - p["paired"] > TOKEN_LIFE_S or now - p["seen"] > TOKEN_IDLE_S]
        if old and self._untouched():
            self._phones = [p for p in self._phones if p not in old]
            self._save()
            for p in old:
                self._cut(p["id"])
                self.say("expired", p.get("name", "Phone"))

    # ------------------------------------------------------------------ opening and closing
    async def _look(self) -> str:
        """Tailscale as it is now: "" when the door may be open, or why not, in words. Anything unknown is a no."""
        if not tailscale_cli():
            return "Tailscale isn't installed on this Mac. The Ken phone app reaches this Mac through Tailscale: install it from tailscale.com, sign in, then turn this on."
        code, out = await tailscale("status", "--json")
        try:
            status = json.loads(out) if code == 0 else {}
            me = status["Self"]
            running = status.get("BackendState") == "Running"
            name = str(me.get("DNSName", "")).rstrip(".")
            owner = str((status.get("User") or {}).get(str(me.get("UserID")), {}).get("LoginName", ""))
        except (ValueError, KeyError, TypeError, AttributeError):
            return "Tailscale didn't answer on this Mac. Open Tailscale, check it's connected, then turn this on."
        if not running or not name:
            return "Tailscale is off or signed out on this Mac. Open Tailscale and connect, then turn this on."
        code, out = await tailscale("serve", "status", "--json")
        try:
            serve = json.loads(out) if code == 0 else None
        except ValueError:
            serve = None
        if not isinstance(serve, dict):
            return "Tailscale didn't say what it is sharing from this Mac, so this stays off."
        if on_the_internet(serve, self.port):
            return "Tailscale Funnel is putting this on the open internet, so it was turned off. Turn Funnel off for it in Tailscale, then turn this on."
        self.name, self.owner = name, owner
        return ""

    async def start(self) -> bool:
        if self.runner is not None:
            return True
        self.problem = await self._look()
        if self.problem:
            return False
        app = web.Application(middlewares=[self._guard], client_max_size=64 * 1024)
        app.router.add_route("*", "/app/ken/{rest:.*}", self._ken)
        app.router.add_route("*", "/app/{rest:.*}", self._site)
        runner = web.AppRunner(app, access_log=None)  # no access log: URLs can carry a token
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", self.port).start()  # this computer only, always
        except OSError as e:
            await runner.cleanup()
            self.problem = f"Another program on this Mac is using port {self.port}, which the Ken phone app needs."
            log.warning("the phone door's port %d could not be opened: %s", self.port, e)
            return False
        code, out = await tailscale("serve", "--bg", f"--https={self.port}", f"http://127.0.0.1:{self.port}")
        if code != 0:
            await runner.cleanup()
            await tailscale("serve", f"--https={self.port}", "off")
            self.problem = ("Tailscale couldn't share this with your phone. In Tailscale's admin console, turn on HTTPS certificates "
                            "(DNS → HTTPS Certificates), then turn this on again.")
            log.warning("tailscale serve failed (%s): %s", code, out[-300:])
            return False
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=10), auto_decompress=False)
        self.runner = runner
        self.say("on", f"listening for paired phones at {self.address()}")
        return True

    async def stop(self) -> None:
        runner, self.runner = self.runner, None
        session, self.session = self.session, None
        for phone_id in list(self.open):
            self._cut(phone_id)
        if runner is not None:
            await runner.cleanup()
        if session is not None:
            await session.close()

    async def watch(self) -> None:
        """Opens the door when it's switched on, and keeps looking: a door that Tailscale now shows to the internet, or
        that Tailscale no longer vouches for, is shut until that is put right."""
        while True:
            try:
                if self.on():
                    was = (self.runner is not None, self.problem)
                    if self.runner is None:
                        await self.start()
                    else:
                        problem = await self._look()
                        if problem:
                            self.problem = problem
                            await self.stop()
                            self.say("shut", problem)
                    self._expire()
                    if was != (self.runner is not None, self.problem):
                        self.changed()
            except Exception:
                log.exception("the phone door's check failed")
            await asyncio.sleep(CHECK_S)

    # ------------------------------------------------------------------ who is asking
    def _place(self, request: web.Request) -> str:
        """Where a request came from: the address Tailscale says (it adds it last), or this computer."""
        forwarded = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
        return forwarded[:60] if forwarded else (request.remote or "?")

    def _waiting(self, place: str) -> float:
        until, _ = self.waits.get(place, (0.0, 0))
        return max(0.0, until - time.time())

    def _failed(self, place: str) -> None:
        now = time.time()
        recent = [t for t in self.fails.get(place, []) if now - t < 60] + [now]
        self.fails[place] = recent
        if len(recent) >= FAILS_PER_MIN:
            times = self.waits.get(place, (0.0, 0))[1] + 1
            self.waits[place] = (now + 60 * 2 ** min(times - 1, 6), times)  # 1 minute, then 2, 4 … up to about an hour
            self.fails[place] = []
            self.say("refused", f"too many wrong tries from {place}: it waits {int(self.waits[place][0] - now)} s")
        if len(self.fails) > 2000:  # never an unbounded list of strangers
            self.fails.clear()

    def _phone(self, request: web.Request, in_url: bool) -> dict | None:
        auth = request.headers.get("Authorization", "")
        given = auth[7:] if auth.startswith("Bearer ") else (request.query.get("token", "") if in_url else "")
        if not given or not self._untouched():
            return None
        digest = hashlib.sha256(given.encode()).hexdigest()
        now = time.time()
        for p in self._phones:
            if hmac.compare_digest(p["hash"], digest):
                if now - p["paired"] > TOKEN_LIFE_S or now - p["seen"] > TOKEN_IDLE_S:
                    self._expire()
                    return None
                place = self._place(request)
                if (p["id"], place) not in self.known_places:
                    self.known_places.add((p["id"], place))
                    if place != p.get("address"):
                        self.say("new-address", f"{p.get('name', 'Phone')} from {place}")
                p["seen"], p["address"] = now, place
                if now - self._seen_written.get(p["id"], 0) > SEEN_WRITE_S:
                    self._seen_written[p["id"]] = now
                    self._save()
                return p
        return None

    @web.middleware
    async def _guard(self, request: web.Request, handler):
        """Before anything else: the right name, no foreign web page, the right Tailscale login, and not someone guessing."""
        local = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        if request.headers.get("Host", "").lower() not in local | {self.address()}:  # a web page that re-pointed its own name here
            return _json({"error": "wrong address"}, 421)
        origin = request.headers.get("Origin")  # the phone app's own socket sends the door's address; a web page sends its own
        if origin and origin.lower() not in {f"http://{h}" for h in local} | {f"https://{self.address()}"}:
            self.say("refused", "a web page tried to use the door")
            return _json({"error": "Untrusted origin."}, 403)
        if request.method == "OPTIONS":  # no page elsewhere is ever told it may call this
            return _json({"error": "not_found"}, 404)
        login = request.headers.get("Tailscale-User-Login")
        via_tailscale = "X-Forwarded-For" in request.headers
        if (login is not None or via_tailscale) and self.owner and login != self.owner:
            self.say("refused", f"someone else on Tailscale ({(login or 'no login')[:60]})")
            return _json({"error": "This Ken belongs to someone else."}, 403)
        place = self._place(request)
        if (wait := self._waiting(place)) > 0:
            return web.json_response({"error": "Too many wrong tries. Wait a little and try again."}, status=429,
                                     headers={"Retry-After": str(int(wait) + 1)})
        return await handler(request)

    def _signed_out(self, request: web.Request) -> web.Response:
        self._failed(self._place(request))
        return _json({"error": "signed_out"}, 401)

    # ------------------------------------------------------------------ the site's part
    async def _site(self, request: web.Request) -> web.Response:
        path, method = request.path, request.method
        if path == "/app/pair" and method == "POST":
            return await self._pair(request)
        phone = self._phone(request, in_url=False)
        if phone is None:
            return self._signed_out(request)
        mac = platform.node().removesuffix(".local") or "Your Mac"
        if path == "/app/me" and method == "GET":
            return _json({"name": mac, "email": "", "plan": "Your Mac", "status": "active", "message": "", "active": True,
                          "welcome": False, "own": True})
        if path == "/app/status" and method == "GET":
            return _json({"stage": "ready"})
        if path == "/app/push" and method == "POST":
            return _json({"ok": True})  # notifications from your own Mac aren't built yet: accepted, not kept
        if path == "/app/voice/status" and method == "GET":
            return _json({"available": False, "seconds_left": 0, "minutes": 0, "resets_on": "",
                          "message": "Voice calls aren't available with Ken on your own Mac yet."})
        if path == "/app/apps/status" and method == "GET":
            return _json({})
        if path == "/app/unpair" and method == "POST":  # the phone signs out: it tells the Mac, which forgets it
            self.remove(phone["id"])
            return _json({"ok": True})
        return _json({"error": "not_found"}, 404)

    async def _pair(self, request: web.Request) -> web.Response:
        place = self._place(request)
        try:
            body = await request.json()
            given = re.sub(r"[^A-Z0-9]", "", str(body.get("code", "")).upper())
            name = re.sub(r"[\x00-\x1f\x7f]", "", str(body.get("name", ""))).strip()[:60] or "Phone"
        except Exception:
            given, name = "", "Phone"
        pairing = self.pairing
        if not pairing or pairing["until"] < time.time():
            self.pairing = None
            self._failed(place)
            return _json({"error": "no_code", "message": "No code is waiting. On your Mac: Settings → Phone → Pair a phone."}, 401)
        if not given or not hmac.compare_digest(given.encode(), pairing["code"].encode()):
            pairing["tries"] += 1
            self._failed(place)
            if pairing["tries"] >= PAIR_TRIES:
                self.pairing = None
                self.say("refused", f"five wrong pairing codes (last from {place}): the code is dead")
                self.changed()
            return _json({"error": "wrong_code", "message": "That code isn't right. Check it on your Mac and try again."}, 401)
        self.pairing = None  # one use
        if not self._untouched():
            return _json({"error": "no_code", "message": "Pairing was stopped. Make a new code on your Mac."}, 401)
        token = secrets.token_urlsafe(32)
        now = time.time()
        phone = {"id": secrets.token_hex(6), "name": name, "hash": hashlib.sha256(token.encode()).hexdigest(),
                 "paired": now, "seen": now, "address": place}
        self._phones.append(phone)
        self._save()
        self.known_places.add((phone["id"], place))
        self.say("paired", f"{name} from {place}")
        self._tell(f"📱 A phone was just paired with Ken on this Mac: {name}. Not you? Remove it in Settings → Phone.")
        self.changed()
        mac = platform.node().removesuffix(".local") or "Your Mac"
        return _json({"token": token, "user": {"name": mac, "email": ""}, "mac": mac, "expires": int(now + TOKEN_LIFE_S)})

    # ------------------------------------------------------------------ Ken's part
    async def _ken(self, request: web.Request) -> web.StreamResponse:
        path, method = request.path[len("/app/ken"):] or "/", request.method
        rule = next(((m, q) for m, p, q in ALLOWED if method in m.split() and p.fullmatch(path)), None)
        phone = self._phone(request, in_url=bool(rule and rule[1]))
        if phone is None:
            return self._signed_out(request)
        body: bytes | None = None
        if rule and path == "/api/setup" and method == "POST":
            body = await request.read()
            try:
                asked = json.loads(body)
                fine = isinstance(asked, dict) and asked.get("action") in SETUP_ACTIONS and not ({"code", "token", "key"} & set(asked))
            except ValueError:
                fine = False
            rule = rule if fine else None
        if rule is None or ".." in path.split("/") or re.search(r"%2f|%5c|\\\\", request.raw_path.split("?")[0], re.I):  # no hidden slashes
            mac_only = MAC_ONLY.fullmatch(path) and method != "GET"
            self.say("refused", f"{phone.get('name', 'Phone')} {method} {path[:120]}")
            return _json({"error": MAC_ONLY_TEXT if mac_only else "not_found"}, 404)
        if method != "GET" and not QUIET.fullmatch(path):
            self.say("did", f"{phone.get('name', 'Phone')} {method} {path[:120]}")
        mine = self.open.setdefault(phone["id"], set())
        headers = {k: request.headers[k] for k in PASS_UP if k in request.headers}
        try:
            headers["Authorization"] = "Bearer " + (self.home / "web-token").read_text().strip()
        except OSError:
            return _json({"error": "Ken on your Mac isn't answering. Try again in a moment."}, 503)
        query = [(k, v) for k, v in request.query.items() if k != "token"]
        url = URL.build(scheme="http", host="127.0.0.1", port=self.engine_port, path=path).with_query(query)
        if request.headers.get("Upgrade", "").lower() == "websocket":
            if sum(isinstance(t, web.WebSocketResponse) for t in mine) >= MAX_SOCKETS:
                return _json({"error": "Too many connections from this phone."}, 429)
            return await self._socket(request, url.with_scheme("ws"), headers, mine)
        uploading = method != "GET" and bool(UPLOADS.fullmatch(path))
        if uploading:
            if self.uploads.get(phone["id"], 0) >= MAX_UPLOADS:
                return _json({"error": "Too many uploads at once from this phone."}, 429)
            self.uploads[phone["id"]] = self.uploads.get(phone["id"], 0) + 1
        task = asyncio.current_task()
        mine.add(task)
        try:
            data = body if body is not None else (request.content if request.can_read_body else None)  # streamed, never held whole
            async with self.session.request(method, url, headers=headers, data=data, allow_redirects=False) as up:
                out = web.StreamResponse(status=up.status, headers={k: up.headers[k] for k in PASS_DOWN if k in up.headers})
                await out.prepare(request)
                async for chunk in up.content.iter_chunked(64 * 1024):
                    await out.write(chunk)
                await out.write_eof()
                return out
        except aiohttp.ClientConnectionError:
            return _json({"error": "Ken on your Mac isn't answering. Try again in a moment."}, 503)
        finally:
            mine.discard(task)
            if uploading:
                self.uploads[phone["id"]] -= 1

    async def _socket(self, request: web.Request, url: URL, headers: dict, mine: set) -> web.StreamResponse:
        headers = {"Authorization": headers["Authorization"], "x-ken-client": "phone"}  # Ken stays quiet elsewhere while it's open
        try:
            up = await self.session.ws_connect(url, headers=headers)
        except aiohttp.ClientError:
            return _json({"error": "Ken on your Mac isn't answering. Try again in a moment."}, 503)
        down = web.WebSocketResponse(heartbeat=25)
        await down.prepare(request)
        mine.add(down)

        async def pump(src, dst) -> None:
            async for msg in src:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    await dst.send_str(msg.data)
                elif msg.type == aiohttp.WSMsgType.BINARY:
                    await dst.send_bytes(msg.data)
                else:
                    break

        pumps = [asyncio.ensure_future(pump(up, down)), asyncio.ensure_future(pump(down, up))]
        try:
            await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for p in pumps:
                p.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)
            mine.discard(down)
            await up.close()
            await down.close()
        return down


def _qr(link: str) -> str:
    """The pairing link as a picture for the phone's camera. "" when it can't be drawn (the code can still be typed)."""
    try:
        import segno
        return segno.make(link, error="m").svg_inline(scale=4, border=2, omitsize=True, dark="#111", light="#fff")
    except Exception:
        return ""
