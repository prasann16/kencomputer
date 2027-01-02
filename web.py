"""The web app's server: serves web/ and a small JSON + WebSocket API over the engine.

Local by default (127.0.0.1:7777). Access needs the token in ~/.ken/web-token —
`ken open` logs you in by visiting /login?token=… which sets a cookie. The UI is
plain files served from the repo, so a `git pull` + restart is a UI update; open
pages see the new revision on reconnect and reload themselves.
"""

from __future__ import annotations

import asyncio
import shutil
import hmac
import json
import logging
import os
import secrets
import re
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from aiohttp import WSMsgType, web

import runtimes
from engine import HOME, Engine, _library_on, settings_ai

log = logging.getLogger("ken")
FIRST_TASK = "onboarding-first-task"  # the client_id the site's welcome sends its first task with (ken-hosted onboarding.ts)

WEB_DIR = Path(__file__).parent / "web"
COOKIE = "ken_token"
MAX_UPLOAD = 200 * 1024 * 1024
TODO_BODY_MAX = 8 * 1024  # bytes of a request that changes one to-do (the to-do itself is capped in todo.py)
TASKS_ROWS = 50  # rows of each read-only list on the Tasks card
# Big files (a phone's raw video) come in pieces: a proxy in front of a Ken in the cloud refuses any one request over
# 100 MB. Each piece is appended to <chat files>/.uploads/<id>.part, and the last one moves it into place.
MAX_PIECED = 4 * 1024 ** 3
PIECE_DIR = ".uploads"
# Hosted Settings → Apps: the connected apps, named, kept a minute (apps_list), so a second look is instant.
APPS_KEEP_S = 60
WATCH_APP_S, WATCH_APP_EVERY_S = 300, 5  # after Connect on their own computer: how long, how often Ken looks (web._watch_app)


def apps_files_safe(url: str) -> bool:
    import ken_account
    return ken_account.safe_url(url)
_APPS_KEPT: dict = {}


def read_only(path: Path) -> None:
    """What they send stays as they sent it: readable, never overwritten. Ken once ran an ffmpeg command with two inputs
    in the wrong order and wrote another video over the clip they had just uploaded (owner, 2026-12-03). Ken still
    reads, cuts and copies it; a command that tries to write over it fails instead."""
    try:
        path.chmod(0o444)
    except OSError:
        pass


def load_token(home: Path) -> str:
    """The app's access token. A hosting service that signs people in itself sets KEN_WEB_TOKEN and sends it
    as a Bearer token on every request it forwards; otherwise Ken makes one and keeps it in ~/.ken/web-token."""
    f = home / "web-token"
    if given := os.environ.get("KEN_WEB_TOKEN", "").strip():
        if len(given) < 24:
            raise ValueError("KEN_WEB_TOKEN must be at least 24 characters.")
        f.write_text(given + "\n")  # `ken open` and Ken's own requests to its app read it here
        f.chmod(0o600)
        return given
    try:
        tok = f.read_text().strip()
        if tok:
            return tok
    except FileNotFoundError:
        pass
    tok = secrets.token_urlsafe(24)
    f.write_text(tok + "\n")
    f.chmod(0o600)
    return tok


def hosted_web() -> bool:
    """Ken on a computer in the cloud that people use in their browser (KEN_PLATFORM names the host)."""
    return bool(os.environ.get("KEN_PLATFORM"))


def logout_url() -> str:
    """Hosted Ken: the host's sign-out, beside the account page KEN_ACCOUNT_URL names ("/account" → "/auth/logout")."""
    account = os.environ.get("KEN_ACCOUNT_URL", "")
    return urllib.parse.urljoin(account, "/auth/logout") if hosted_web() and account else ""


def trusted_origins(request: web.Request) -> set[str]:
    """Where a request to this app may come from: this app's own page. Behind an HTTPS proxy Ken sees plain http and
    often an internal address as its host, while the browser's page is https://the public name: the https form,
    the name a proxy forwards (X-Forwarded-Host, X-Forwarded-Proto) and KEN_PUBLIC_ORIGINS count too. A page
    elsewhere can't send those headers here without a preflight, which this check refuses."""
    hosts = {request.host}
    forwarded = request.headers.get("X-Forwarded-Host", "").split(",")[0].strip()
    if forwarded:
        hosts.add(forwarded)
    proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
    schemes = {request.scheme, "https"} | ({proto} if proto in ("http", "https") else set())
    origins = {f"{scheme}://{host}" for scheme in schemes for host in hosts}
    origins |= {o.strip().rstrip("/") for o in os.environ.get("KEN_PUBLIC_ORIGINS", "").split(",") if o.strip()}
    return origins


USAGE_HEADER = "X-Ken-Usage"  # what the hosting service says is left of the plan, shown in the app


def plan_usage(request: web.Request) -> dict | None:
    """The plan usage a hosting service passes with each request: {"plan": "...", "lines": [{"label", "left", "of"?,
    "low"?}], "note"?, "manage_url"?}. Shown as given; anything malformed is ignored."""
    raw = request.headers.get(USAGE_HEADER, "")
    if not raw or len(raw) > 4000:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    text = lambda v, n=120: str(v)[:n] if isinstance(v, (str, int, float)) else ""
    lines = [{"label": text(l.get("label")), "left": text(l.get("left")), "of": text(l.get("of")), "low": bool(l.get("low"))}
             for l in data.get("lines", []) if isinstance(l, dict) and l.get("label")][:6]
    link = lambda k: (lambda u: u if u.startswith(("https://", "/")) else "")(text(data.get(k)))
    return {"plan": text(data.get("plan")), "lines": lines, "note": text(data.get("note"), 300),
            "manage_url": link("manage_url"),
            # Ken AI credits: what's left (month plus added), added credits, the free trial, and where to add or upgrade.
            "credits_left": text(data.get("credits_left")), "added": text(data.get("added")), "free": bool(data.get("free")),
            "topup_url": link("topup_url"), "upgrade_url": link("upgrade_url")}


def _json(data, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, dumps=lambda d: json.dumps(d, default=str))


# After a voice call: one more turn for Ken, so nothing said on the call falls through.
VOICE_FOLLOW_UP = (
    "(A voice call with them just ended; the call is below. Go through it now, quietly: no progress messages, your "
    "only message is the last one.\n"
    "1. Save to memory anything worth keeping that isn't saved yet.\n"
    "2. Do whatever they asked for that didn't get done on the call. What you already did for them during the call "
    "(their requests from it are in this chat) is done: don't do it twice. Anything that goes out to other people or "
    "spends money (sending an email or a message, posting, paying): prepare it and ask them first.\n"
    "3. Then reply in a line or two starting \"From our call:\" with what you saved and did. If there was nothing to "
    "save or do, reply exactly NOTHING_TO_SAY.)\n\nThe call:\n"
)

# Whether anyone is using this Ken right now: when someone last asked it anything, and the pages open on it.
# Hosted Ken updates itself only in a quiet spell (bot.py update_when_quiet).
LAST_ASKED = time.monotonic()
OPEN_PAGES: set = set()
DOWNLOADS: set = set()  # files going out through download links right now (a big one takes many minutes)
UPLOADS: set = set()  # pieces of a big file coming in right now (one piece on a slow phone takes minutes)


def quiet_seconds() -> float:
    """How long nobody has asked this Ken anything, with no page open on it or file going out or coming in (0 while
    there is)."""
    return 0.0 if OPEN_PAGES or DOWNLOADS or UPLOADS else time.monotonic() - LAST_ASKED


# Hosted Ken: a file Ken made that's too big for Telegram is linked as <site>/get/<computer>/<key>/<name> (bot.py
# _link_for). The site passes the key to /api/telegram-downloads/<key> with no sign-in, since in Telegram's own browser
# nobody is signed in: the key is all it has, and it gets that one file in Home's files, for a week, nothing else.
DOWNLOAD_LINKS = "download-links.json"
DOWNLOAD_TTL = 7 * 86400


def _download_links(home: Path) -> dict:
    try:
        links = json.loads((home / DOWNLOAD_LINKS).read_text())
    except (OSError, ValueError):
        return {}
    now = time.time()
    return {k: v for k, v in links.items() if isinstance(v, dict) and isinstance(v.get("name"), str)
            and isinstance(v.get("ts"), (int, float)) and now - v["ts"] < DOWNLOAD_TTL} if isinstance(links, dict) else {}


def share_download(home: Path, name: str) -> str:
    """The key for a download link to the file `name` in Home's files: the one already made for it while it has most
    of its week left (the same file named again keeps its link), else a new one."""
    links = _download_links(home)
    for key, v in links.items():
        if v["name"] == name and time.time() - v["ts"] < DOWNLOAD_TTL / 2:
            return key
    key = secrets.token_hex(12)
    links[key] = {"name": name, "ts": time.time()}
    path = home / DOWNLOAD_LINKS
    path.write_text(json.dumps(links))
    path.chmod(0o600)
    return key


def shared_download(home: Path, key: str) -> str | None:
    """The name of the file a download link's key is for, while the link hasn't expired."""
    if not re.fullmatch(r"[0-9a-f]{24}", key or ""):
        return None
    v = _download_links(home).get(key)
    return v["name"] if v else None


class _Download(web.FileResponse):
    """A file going out through a download link: while it does, Ken isn't quiet (no restart to update) and tells its
    host it's busy, so the computer doesn't fall asleep halfway through a big one."""

    async def prepare(self, request):
        DOWNLOADS.add(self)
        try:
            return await super().prepare(request)
        finally:
            DOWNLOADS.discard(self)


async def use_ai(engine: Engine, setup, ai: str, pid: str = HOME) -> dict:
    """The AI Ken runs on: Ken AI credits ("credits"), or their own Claude ("claude") or ChatGPT ("codex"). Nothing
    signs out. Picked in Settings → AI, in a chat's top bar (`pid`), or by asking Ken (`--use`, or a reply on Telegram):
    a reply in progress finishes on the AI it started on, and the next one opens on this one. Ken AI credits picked
    while their own plan is at its limit are only until it resets, like Ken's own switch."""
    from onboarding import included_ai_key, own_claude
    if ai not in ("credits", "claude", "codex"):
        raise ValueError("Choose Claude, ChatGPT or Ken AI credits.")
    if ai == "credits" and not included_ai_key():
        raise ValueError("Ken AI credits aren't part of this plan.")
    if ai == "claude" and not own_claude():
        raise ValueError(f"Your own Claude isn't connected. Connect it in {settings_ai()} first.")
    codex = getattr(setup, "providers", {}).get("codex")
    if ai == "codex" and not (codex and codex.status().get("connected")):
        raise ValueError(f"Your own ChatGPT isn't connected. Connect it in {settings_ai()} first.")
    if ai == "credits" and (told := engine.switch_to_credits(pid, asked=True)):
        engine.log_message(pid, "ken", told)
        return setup.status()
    engine.back_from_credits(force=True)  # their own pick wins over Ken's switch for now
    await engine.use_brain(pid, "claude" if ai == "credits" else ai)  # Ken AI credits run on Claude
    return await setup.use_credits(ai == "credits")


class WebApp:
    def __init__(self, engine: Engine, home: Path, rev: str = "", transcribe: Callable[[str], str] | None = None, commands: dict[str, Callable] | None = None, setup=None, connections=None, jobs=None, phone=None, privacy=None, shared=None, onboarding=None) -> None:
        self.engine = engine
        self.token = load_token(home)
        self.previews = home / ".previews"  # small copies of videos for watching on a phone (_preview)
        self._preview_locks: dict[str, asyncio.Lock] = {}
        self._thumb_room = asyncio.Semaphore(3)  # small copies of pictures being made at once (_thumb)
        self._thumbs_swept = 0.0
        self._warming = asyncio.Semaphore(1)  # made ahead one at a time, so Ken's own editing keeps the computer
        self._encoding = asyncio.Semaphore(1)  # one encoder at a time, whoever asks: four at once were minutes each
        self._making: dict[str, float] = {}  # watching copies being encoded now: how far along, 0 to 1 (watching)
        self._asked: set[str] = set()  # ...and the ones an app is waiting for (watching)
        self._no_copy: set[str] = set()  # videos ffmpeg couldn't make a copy of: served as they are
        self._storing = asyncio.Semaphore(1)  # watching copies go up to the site one at a time (_store)
        self._store_off_until = 0.0  # the site said no (their Library is off): don't ask again for a while
        self.rev = rev
        self._first_task_released = False  # the welcome's held first task went to Ken (_release_first_task)
        self.transcribe = transcribe
        self.commands = commands or {}
        self.setup = setup
        self.connections = connections
        self.jobs = jobs  # (list, set): the engine's standing jobs
        self.phone = phone  # Ken on your phone (bot.py's Phone)
        self.stick = None  # the Ken stick's set-up on this Mac (stick_setup.Setup), when there is one
        self.phone_door = None  # the Ken phone app's way in to this computer's Ken (phone_door.PhoneDoor), where there is one
        self.privacy = privacy  # (status, set): share anonymous crash reports and usage
        self.shared = shared or {}  # MCP servers every chat shares (ken_mcp.SharedServer), at /mcp/<name>
        self.onboarding = onboarding or (lambda facts: {"covered": engine.apply_onboarding(facts)})  # bot.py adds jobs + checklist
        self.runner: web.AppRunner | None = None
        self.bg: set[asyncio.Task] = set()
        self.websockets: set[web.WebSocketResponse] = set()
        self.phones: set[web.WebSocketResponse] = set()  # the phone app open on screen (the site marks its socket)
        self._app_watches: dict[str, float] = {}  # apps being connected from this computer (_watch_app)

    # ------------------------------------------------------------------ auth

    def _authed(self, request: web.Request) -> bool:
        given = request.cookies.get(COOKIE, "")
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            given = auth[7:]
        return bool(given) and hmac.compare_digest(given.encode(), self.token.encode())

    @web.middleware
    async def auth_mw(self, request: web.Request, handler):
        global LAST_ASKED
        path = request.path
        origin = request.headers.get("Origin")
        if origin and origin not in trusted_origins(request):
            return _json({"error": "Untrusted origin."}, 403)
        if path in ("/login", "/manifest.webmanifest", "/icon.svg") or self._authed(request):
            LAST_ASKED = time.monotonic()
            return await handler(request)
        if path.startswith("/api/"):
            return _json({"error": "not signed in"}, 401)
        return web.Response(
            text=(
                "<!doctype html><meta name=viewport content='width=device-width'>"
                "<body style='font:16px system-ui;padding:40px;background:#F6F4EF;color:#1B1A17'>"
                + ("<h2>Ken is locked</h2><p>Sign in again on the website you use to open Ken.</p>" if hosted_web() else
                   "<h2>Ken is locked</h2><p>Open it with the link from <code>ken open</code> on the Ken computer.</p>")
            ),
            content_type="text/html",
            status=401,
        )

    async def login(self, request: web.Request) -> web.Response:
        given = request.query.get("token", "")
        if not given or not hmac.compare_digest(given, self.token):
            return web.Response(text="Wrong or expired link. Run `ken open` again.", status=403)
        resp = web.HTTPFound("/")
        resp.set_cookie(COOKIE, self.token, max_age=365 * 24 * 3600, httponly=True, samesite="Lax")
        raise resp

    # ---------------------------------------------------------------- helpers

    def _spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self.bg.add(t)
        t.add_done_callback(self.bg.discard)

    async def _body(self, request: web.Request) -> dict:
        try:
            data = await request.json()
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _pid(self, request: web.Request) -> str:
        pid = request.match_info["pid"]
        if pid != HOME:
            try:
                self.engine.get_agent(pid)
            except KeyError:
                raise web.HTTPNotFound(text="no such chat")
        return pid

    # ------------------------------------------------------------------ pages

    async def index(self, request: web.Request) -> web.FileResponse:
        # The live updates socket is this same host: ws:// on this computer, wss:// behind an HTTPS proxy.
        host = request.host if all(c.isalnum() or c in ".-:[]" for c in request.host) else "localhost"
        voice = " wss://api.elevenlabs.io" if hosted_web() else ""  # voice mode's talker (the hosting site connects it)
        return web.FileResponse(WEB_DIR / "index.html", headers={
            "Cache-Control": "no-cache",
            "Content-Security-Policy": f"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self' ws://127.0.0.1:* ws://localhost:* wss://{host}{voice}; object-src 'none'; frame-src 'self'; base-uri 'none'",
        })

    async def static_file(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        path = (WEB_DIR / name).resolve()
        if WEB_DIR.resolve() not in path.parents or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})

    # -------------------------------------------------------------------- api

    async def meta(self, request):
        return _json({"rev": self.rev, "voice": self.transcribe is not None, "commands": sorted(self.commands),
                      # busy: don't restart the engine (e.g. to update) now
                      "busy": self.engine.busy() or bool(self.setup and self.setup.active),
                      # In the cloud: no Mac features, and the plan's usage when the hosting service passes it.
                      "hosted": hosted_web(), "usage": plan_usage(request),
                      "browser": hosted_web() and os.environ.get("KEN_BROWSER") == "1",
                      "timezone": os.environ.get("TZ", ""), "account_url": os.environ.get("KEN_ACCOUNT_URL", ""),
                      "logout_url": logout_url(), "off": self.engine.is_off(),
                      # Agents (a chat per part of their life) in the sidebar: on for everyone
                      "agents": True})

    async def engine_update(self, request):
        """The Mac app: which engine update is running and what it changed (engine_updates.py). {} where there are none."""
        import engine_updates
        if request.method == "PUT":  # {track: "beta" | "stable"}: Settings' switch
            track = (await self._body(request)).get("track")
            if track not in engine_updates.TRACKS:
                return _json({"error": "say track: stable or beta"}, 400)
            if engine_updates.launcher() is None:
                return _json({"error": "This Ken doesn't update this way."}, 400)
            engine_updates.set_track(self.engine.home, track)
        return _json(engine_updates.status(self.engine.home) or {})

    async def engine_update_back(self, request):
        """Go back to the version before; it starts at the next quiet moment."""
        import engine_updates
        status = engine_updates.go_back(self.engine.home)
        return _json(status) if status else _json({"error": "There's no earlier version to go back to."}, 400)

    async def power(self, request):
        """The off switch: {on: false} stops everything Ken is doing now and keeps it off; {on: true} turns it back on."""
        on = (await self._body(request)).get("on")
        if not isinstance(on, bool):
            return _json({"error": "say on: true or false"}, 400)
        await self.engine.switch(on)
        return _json({"off": self.engine.is_off()})

    def _until(self, status: dict) -> dict:
        """Ken's own switch to Ken AI credits (their plan at its limit): until when, while it lasts."""
        if (until := self.engine.credits_until()) and isinstance(status.get("providers", {}).get("claude"), dict):
            status["providers"]["claude"]["credits_until"] = until
        return status

    async def setup_status(self, request):
        self.engine.back_if_reset()
        return _json(self._until(self.setup.status()) if self.setup else {
            "connected": True, "backend": self.engine.backend(HOME),
            "providers": {name: {"connected": True} for name in self.engine.brains},
            "phone": "done", "voice": {"state": "ready"},
        })

    async def setup_action(self, request):
        """Connect either account without changing the other account or chat's choice."""
        b = await self._body(request)
        try:
            if b.get("action") == "start":
                return _json(await self.setup.start(backend=b.get("backend")))
            if b.get("action") == "get-ready":  # Try again after a failed download
                runtimes.get_ready("codex" if b.get("backend") == "codex" else "claude")
                return _json(self.setup.status() if self.setup else {})
            if b.get("action") == "skip-phone":
                return _json(self.setup.skip_phone())
            if b.get("action") == "ai":  # the first screen: how Ken should think ("credits", "claude", "codex")
                ai = str(b.get("ai", ""))
                result = await self._choose_ai(ai)
                self._release_first_task()
                return _json(self.setup.status() if ai == "credits" else result)
            if b.get("action") == "token":  # a Claude token made with `claude setup-token` on another computer
                return _json(await self.setup.save_token(str(b.get("token", ""))))
            if b.get("action") == "api-key":
                return _json(await self.setup.save_api_key(str(b.get("key", "")), backend=b.get("backend")))
            if b.get("action") == "disconnect":
                return _json(await self.setup.disconnect(backend=b.get("backend")))
            if b.get("action") == "auto-credits":  # Settings → AI: keep going on Ken AI credits at a plan's limit
                return _json(self._until(self.setup.keep_going_on_credits(bool(b.get("on")))))
            if b.get("action") == "use":  # Settings → AI (or asking Ken: `--use`): "credits", "claude" or "codex"
                return _json(self._until(await use_ai(self.engine, self.setup, str(b.get("ai", "")))))
            if b.get("code"):
                return _json(await self.setup.submit(str(b["code"]), backend=b.get("backend")))
        except (RuntimeError, ValueError) as exc:
            return _json({"error": str(exc)}, 400)
        except Exception:
            log.exception("Connecting the brain failed")
            return _json({"error": "Something went wrong connecting. Click Connect to try again."}, 500)
        return _json({"error": "Nothing to do."}, 400)

    async def connections_status(self, request):
        return _json(await asyncio.to_thread(self.connections.status) if self.connections else {})

    async def connections_change(self, request):
        """Connect or disconnect: email {address, password, imap_host?} or ?address=, calendar {url} or ?index=,
        apple-calendar {apple_id, password}."""
        if not self.connections:
            return _json({"error": "Connections aren't available here."}, 400)
        kind, b = request.match_info["kind"], (await self._body(request) if request.method == "POST" else {})
        try:
            if kind == "browser" and request.method == "POST":
                return _json(await self.connections.choose_browser(str(b.get("id", "")), str(b.get("action", "select"))))
            if kind == "email-provider":  # who runs their email, and how to make the password Ken signs in with
                from connections import email_provider
                return _json(await asyncio.to_thread(email_provider, str(b.get("address", ""))))
            if kind == "email":
                if request.method == "DELETE":
                    return _json(await self.connections.disconnect_email(request.query.get("address", "")))
                return _json(await self.connections.connect_email(str(b.get("address", "")), str(b.get("password", "")), str(b.get("imap_host", ""))))
            if kind == "apple-calendar" and request.method == "POST":  # removed like any calendar (?index=)
                return _json(await self.connections.connect_apple_calendar(str(b.get("apple_id", "")), str(b.get("password", ""))))
            if kind == "calendar":
                if request.method == "DELETE":
                    return _json(await self.connections.remove_calendar(int(request.query.get("index", -1))))
                return _json(await self.connections.add_calendar(str(b.get("url", ""))))
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)
        raise web.HTTPNotFound()

    async def jobs_list(self, request):
        return _json(self.jobs[0]() if self.jobs else [])

    async def jobs_change(self, request):
        """Switch a standing job on or off, or move its time: {on?, time?, agent?}."""
        if not self.jobs:
            return _json({"error": "Jobs aren't available here."}, 400)
        b = await self._body(request)
        try:
            return _json(self.jobs[1](request.match_info["name"], b.get("on"), b.get("time"), str(b.get("agent") or "")))
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)

    async def send_feedback(self, request):
        """Settings → Send feedback: {text, email?} to the people who make Ken."""
        import crash

        b = await self._body(request)
        if not str(b.get("text", "")).strip():
            return _json({"error": "Write something first."}, 400)
        if not crash.feedback(str(b.get("text", "")), str(b.get("email", ""))):
            return _json({"error": "Couldn't send it from this Ken. Try again later."}, 400)
        return _json({"ok": True})

    async def ui_error(self, request):
        """A part of the chat page broke and hid itself: {where, message}. Reported like any error, when reports are on."""
        import crash

        b = await self._body(request)
        where = str(b.get("where", ""))[:40]
        crash.report(None, f"Chat page ({where}): {str(b.get('message', ''))[:4000]}", handled=True, where=f"web.{where}")
        return _json({"ok": True})

    async def privacy_settings(self, request):
        """Share anonymous crash reports and usage counts: read it, or {share: bool} to change it."""
        if not self.privacy:
            return _json({"share": False})
        if request.method == "PUT":
            return _json(self.privacy[1](bool((await self._body(request)).get("share"))))
        return _json(self.privacy[0]())

    async def phone_status(self, request):
        return _json(self.phone.status() if self.phone else {})

    async def phone_change(self, request):
        """Connect Ken on your phone with a BotFather token {token}, or disconnect it."""
        if not self.phone:
            return _json({"error": "Ken on your phone isn't available here."}, 400)
        if request.method == "DELETE":
            return _json(await self.phone.disconnect())
        try:
            return _json(await self.phone.connect(str((await self._body(request)).get("token", ""))))
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)

    async def phone_door_status(self, request):
        return _json(self.phone_door.view() if self.phone_door else {})

    async def phone_door_change(self, request):
        """The Ken phone app and this computer's Ken. {do: "on"} opens the door (paired phones only, through Tailscale),
        {do: "off"} closes it and forgets every phone, {do: "pair"} shows a new code for a phone, {do: "cancel"} ends
        it, {do: "remove", id} removes one phone, {do: "remove-all"} every phone. Done on this computer only: the door
        itself never passes these on."""
        if not self.phone_door:
            return _json({"error": "The Ken phone app connects to your own computer from the Ken app on that computer."}, 400)
        b = await self._body(request)
        do = b.get("do")
        try:
            if do in ("on", "off"):
                return _json(await self.phone_door.switch(do == "on"))
            if do == "pair":
                return _json(self.phone_door.pair())
            if do == "cancel":
                return _json(self.phone_door.cancel_pairing())
            if do == "remove":
                return _json(self.phone_door.remove(str(b.get("id", ""))))
            if do == "remove-all":
                return _json(self.phone_door.remove_all())
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)
        return _json({"error": "Nothing to do."}, 400)

    async def stick_status(self, request):
        return _json(self.stick.view() if self.stick else {})

    async def stick_change(self, request):
        """The Ken stick. {do: "setup"} starts set-up or carries on after their hand step, {do: "wifi", name, password}
        gives the stick its Wi-Fi (passed on to the stick, never kept or logged here), {do: "later"} stops asking about
        the one plugged in, {do: "forget"} removes the stick from this computer."""
        if not self.stick:
            return _json({"error": "The Ken stick is set up from the Ken app on a Mac."}, 400)
        b = await self._body(request)
        do = b.get("do")
        if do == "setup":
            self.stick.begin()
        elif do == "wifi":
            name, password = str(b.get("name", "")).strip(), str(b.get("password", ""))
            if not name or len(name) > 32 or len(password) > 63 or re.search(r"[\t\r\n]", name + password):
                return _json({"error": "Check the Wi-Fi name and password."}, 400)
            self.stick.begin({"name": name, "password": password})
        elif do == "later":
            self.stick.not_now()
        elif do == "forget":
            if self.stick.busy():
                return _json({"error": "Set-up is still running."}, 409)
            await self.stick.door.forget()
            self.stick.state = {"step": "idle"}
            self.stick.changed()
        else:
            return _json({"error": "unknown"}, 400)
        return _json(self.stick.view())

    async def telegram_update(self, request):
        """Hosted Ken: a Telegram update its host pushes (see bot.py's Phone.receive)."""
        if not self.phone or os.environ.get("KEN_TELEGRAM_PUSH") != "1":
            return _json({"error": "not found"}, 404)
        try:
            data = await request.json()
        except Exception:
            return _json({"error": "invalid update"}, 400)
        if not isinstance(data, dict):
            return _json({"error": "invalid update"}, 400)
        if not await self.phone.receive(data):
            return _json({"error": "Ken's Telegram is still starting"}, 503)
        return _json({"ok": True})

    async def app_connected(self, request):
        """Hosted Ken: its host says an app was just connected through a link Ken gave (see engine.app_connected)."""
        _APPS_KEPT.clear()  # what's connected may change: Settings asks afresh
        import apps
        if not apps.hosted():
            return _json({"error": "not found"}, 404)
        try:
            data = await request.json()
            slug, name = str(data["slug"]), str(data.get("name") or data["slug"])
        except Exception:
            return _json({"error": "invalid"}, 400)
        if not re.fullmatch(r"[a-z0-9_-]{1,60}", slug):
            return _json({"error": "invalid"}, 400)
        return _json({"ok": True, "chat": await self.engine.app_connected(slug, name[:80])})

    async def apps_reconnect(self, request):
        """Hosted Ken: its host moved their apps to Ken's own Composio; one note in the chat asking them to reconnect
        the apps they had. {"id": "...", "apps": [{"slug", "name", "url"}]}, each url the host's Connect link."""
        _APPS_KEPT.clear()  # what's connected may change: Settings asks afresh
        import apps
        if not apps.hosted():
            return _json({"error": "not found"}, 404)
        try:
            data = await request.json()
            note_id = str(data["id"])
            given = [(str(a["slug"]), str(a.get("name") or a["slug"]), str(a["url"])) for a in data["apps"]][:30]
        except Exception:
            return _json({"error": "invalid"}, 400)
        ok = re.fullmatch(r"[A-Za-z0-9_-]{1,80}", note_id) and given and all(
            re.fullmatch(r"[a-z0-9_-]{1,60}", slug) and re.fullmatch(rf"https://[A-Za-z0-9.-]+(:\d+)?/account/apps/connect/{slug}", url)
            for slug, _, url in given)
        if not ok:
            return _json({"error": "invalid"}, 400)
        names = [{"slug": slug, "name": re.sub(r"[\[\]()\n]", "", name)[:80] or slug, "url": url} for slug, name, url in given]
        self.engine.apps_reconnect(note_id, names)
        return _json({"ok": True})

    async def credits_low(self, request):
        """Hosted Ken: its host says most of the Ken AI credits are used (once per threshold): a note in the chat."""
        import apps
        if not apps.hosted():
            return _json({"error": "not found"}, 404)
        try:
            used = int((await request.json()).get("used_pct", 80))
        except Exception:
            return _json({"error": "invalid"}, 400)
        self.engine.credits_low(max(1, min(used, 100)))
        return _json({"ok": True})

    async def big_file(self, request):
        """Hosted Ken: files too big for Telegram, sent here instead (bot.py's too_big link). GET: what the link is
        waiting for. POST {"files": [<names uploaded into Home's files>]} (or one "file"): here; Ken carries on in Telegram."""
        expired = _json({"error": "This link has expired, was already used, or belongs to another Ken account. Send the file to Ken in Telegram again for a new one."}, 404)
        token = request.match_info["token"]
        if not self.phone:
            return expired
        if request.method == "GET":
            info = self.phone.waiting_file(token)
            return _json(info) if info else expired
        body = await self._body(request)
        names = [str(n) for n in (body.get("files") or [body.get("file", "")])][:50]
        paths = [self.engine.files_dir(HOME) / n for n in names]
        if not names or any(not n or "/" in n or n.startswith(".") or not p.is_file() for n, p in zip(names, paths)):
            return _json({"error": "A file didn't arrive. Try sending it again."}, 400)
        return _json({"ok": True}) if await self.phone.file_arrived(token, paths if "files" in body else paths[0]) else expired

    async def telegram_download(self, request):
        """A download link's file (share_download), as a download: exactly the one file its key is for, from Home's
        files, never any other path. Range requests work (FileResponse), so a big file can resume."""
        name = shared_download(self.engine.home, request.match_info["key"])
        folder = self.engine.files_dir(HOME)
        path = folder / name if name and "/" not in name and "\\" not in name and not name.startswith(".") else None
        if path is None or not path.is_file() or path.resolve().parent != folder.resolve():
            return _json({"error": "This link has expired. Ask Ken for a new one."}, 404)
        return self._serve(path, download=True, kind=_Download)

    async def big_file_upload(self, request):
        """The send-it-here page's own uploads, in pieces into Home's files, only while its link is waiting: the link
        is all that page has (no sign-in), so it can add files for that one request and nothing else."""
        if not self.phone or not self.phone.waiting_file(request.match_info["token"]):
            return _json({"error": "This link has expired or was already used. Ask Ken in Telegram for a new one."}, 404)
        uid = request.match_info.get("uid")
        if uid is None:
            return await self.upload_start(request, HOME)
        if request.path.endswith("/done"):
            return await self.upload_finish(request, HOME, attach=True)
        return await self.upload_piece(request, HOME)

    # Voice mode (hosted): the site's voice service talks; these are what it can ask of Ken. Interface-agnostic: any
    # talker that can make HTTP calls with Ken's web token can use them.
    async def voice_context(self, request):
        """What the talker knows at the start of a call: small, and nothing that isn't fit to say out loud."""
        return _json(self.engine.voice_context())

    ASK_WAIT = 8  # seconds: past this a call goes quiet; longer work says so and finishes in the chat

    async def voice_ask(self, request):
        """Real work, asked for out loud: it goes into the Home chat like a typed message. Ken's answer comes back if
        it's quick; a longer job says so at once and Ken finishes in the chat as usual."""
        text = " ".join(str((await self._body(request)).get("request", "")).split())[:2000]
        if not text:
            return _json({"error": "empty request"}, 400)
        if not self._brain_connected(HOME):
            return _json({"done": True, "answer": "I can't do that yet: an AI account needs connecting in Settings first."})
        said: list[str] = []

        async def listener(t: str) -> None:
            said.append(t)

        work = asyncio.ensure_future(self.engine.send_message(HOME, text, via="voice", listener=listener))
        self.bg.add(work)
        work.add_done_callback(self.bg.discard)
        try:
            await asyncio.wait_for(asyncio.shield(work), self.ASK_WAIT)
        except asyncio.TimeoutError:
            # Not what Ken has said so far: that's it thinking out loud ("Checking your inbox now"), and read out on a
            # call it was a running commentary (owner, 2026-12-10). One plain line; the rest is in the chat.
            return _json({"done": False, "answer": "Ken is still working on it and will finish in the chat."})
        except Exception:
            return _json({"done": True, "answer": "That didn't work just now. It's in the chat to try again."})
        return _json({"done": True, "answer": self.spoken_answer(said)})

    @staticmethod
    def spoken_answer(said: list[str]) -> str:
        """What a call hears back: Ken's answer, which is the last thing it said. What it said on the way there
        ("Let me look at your calendar") goes along marked as earlier lines, so nothing is lost and it isn't read out.
        The last line can also be a sign-off after the real answer ("Saved that too."), so the earlier lines stay
        usable for that case."""
        said = [t.strip() for t in said if t.strip()]
        if not said:
            return "Done."
        answer = said[-1][-2000:]
        if len(said) == 1:
            return answer
        notes = " / ".join(said[:-1])[-600:]
        return (f"Ken's answer: {answer}\n\n(What Ken said earlier while working, usually just thinking out loud. "
                f"Don't read it out; use it only if the answer above doesn't answer them: {notes})")

    async def voice_say(self, request):
        """Ken's reply as sound for a Ken stick's speaker, for the phone app that carries a stick's notes over
        Bluetooth: the same voice, cut into the same sentences, as a stick on Wi-Fi hears (stick.py). Made in a file,
        never played on this computer. Only where that voice exists (a Mac)."""
        text = str((await self._body(request)).get("text", ""))[:20000]
        if not text.strip():
            return _json({"error": "nothing to say"}, 400)
        import base64
        import sys
        if sys.platform != "darwin":
            return _json({"error": "This Ken has no voice for the stick."}, 501)
        import stick
        room = asyncio.Semaphore(4)  # the sentences are made side by side (the voice takes about a second each)

        async def one(sentence: str) -> bytes:
            async with room:
                return await stick.speak(sentence)

        sounds = await asyncio.gather(*map(one, stick.to_say(text)))
        return _json({"rate": stick.RATE, "pieces": [base64.b64encode(pcm).decode() for pcm in sounds if pcm]})

    async def voice_remember(self, request):
        try:
            fact = self.engine.remember(str((await self._body(request)).get("fact", "")))
        except ValueError as e:
            return _json({"error": str(e)}, 400)
        return _json({"ok": True, "saved": fact})

    async def voice_done(self, request):
        """After the call: what was said goes into the chat, so voice and text are one history."""
        b = await self._body(request)
        lines = b.get("lines") if isinstance(b.get("lines"), list) else []
        seconds = b.get("seconds") if isinstance(b.get("seconds"), (int, float)) and 0 <= b.get("seconds") <= 7200 else 0
        message = self.engine.voice_call_done(lines, seconds)
        # Then Ken goes through the call: saves what's worth keeping and does what was asked but not done.
        spoke = any(isinstance(x, dict) and x.get("role") == "you" and str(x.get("text", "")).strip() for x in lines)
        if message and spoke and self._brain_connected(HOME):
            work = asyncio.ensure_future(self.engine.send_message(
                HOME, "", log_user=False, prompt=VOICE_FOLLOW_UP + message["text"][:12000]))
            self.bg.add(work)
            work.add_done_callback(self.bg.discard)
        return _json({"ok": True, "message": message})

    async def onboarding_facts(self, request):
        """What they told the hosting site while their computer was set up (a voice call or a short form): {id, facts:
        {call_name, work, busy, apps, brief ("08:00" or "no"), ken_name, style}}. The same id is applied once, so the
        site can send it again until it gets an answer."""
        b = await self._body(request)
        facts = b.get("facts") if isinstance(b.get("facts"), dict) else {}
        key = str(b.get("id") or "")[:100]
        if not key or not facts:
            return _json({"error": "id and facts, please"}, 400)
        if self.engine.kv_get("onboarding:applied") == key:
            return _json({"ok": True, "already": True})
        result = self.onboarding(facts)
        self.engine.kv_set("onboarding:applied", key)
        return _json({"ok": True, **result})

    async def apps_list(self, request):
        """Hosted Ken's Settings: the apps connected on the host's Apps page. The answer is kept a minute
        (_APPS_KEPT), so opening Settings again doesn't ask the apps again; any change here (connect, disconnect, a
        move) drops it, and ?fresh=1 skips it (back from connecting one)."""
        import apps
        if not apps.on():
            return _json({"error": "not found"}, 404)
        kept = _APPS_KEPT.get("answer")
        if kept and time.monotonic() - kept[0] < APPS_KEEP_S and not request.query.get("fresh"):
            return _json(kept[1])
        try:
            data = await asyncio.to_thread(apps.fetch)
        except Exception:
            return _json({"error": "Couldn't check your apps just now."}, 502)
        # Each app's accounts, named (apps.with_accounts): the apps tools are asked here, never in the browser.
        connected = await asyncio.to_thread(apps.with_accounts, data.get("connected", []))
        answer = {"connected": connected, "apps_url": data.get("apps_url", "")}
        _APPS_KEPT["answer"] = (time.monotonic(), answer)
        return _json(answer)

    async def apps_refresh(self, request):
        """Hosted Ken's Settings → Apps, right after they moved to Ken's own apps server: ask the host where the apps
        are now (never taken from the browser), so it takes at once rather than at the next minute's check-in."""
        _APPS_KEPT.clear()  # what's connected may change: Settings asks afresh
        import apps
        if not apps.hosted():
            return _json({"error": "not found"}, 404)
        try:
            await asyncio.to_thread(apps.refresh_server)
        except Exception:
            return _json({"error": "Couldn't check just now."}, 502)
        return _json({"ok": True, "apps": apps.mcp_ready()})

    async def apps_disconnect(self, request):
        """Hosted Ken's Settings → Apps: disconnect one account ({"app", "account"}: the apps tools' id from /api/apps)."""
        _APPS_KEPT.clear()  # what's connected may change: Settings asks afresh
        import apps
        if not apps.on() or not apps.mcp_ready():
            return _json({"error": "not found"}, 404)
        b = await self._body(request)
        slug, account = str(b.get("app", "")), str(b.get("account", ""))
        if not re.fullmatch(r"[a-z0-9_-]{1,60}", slug) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", account):
            return _json({"error": "invalid"}, 400)
        try:
            await asyncio.to_thread(apps.disconnect, slug, account)
        except Exception:
            return _json({"error": "Couldn't disconnect that account just now. Try again in a minute."}, 502)
        return _json({"ok": True})

    # ------------------------------------------------ their Ken account, on their own computer (ken_account.py)

    def _account_changed(self) -> None:
        """Signed in or out, or their plan changed: the apps tools follow, and Settings and Ken ask afresh."""
        import ken_account
        ken_account.apply_env()
        _APPS_KEPT.clear()
        if self.engine.apps_changed is not None:
            self.engine.apps_changed()

    async def account(self, request):
        """Settings → Apps on their own computer: who's signed in and where apps stand. POST {"action": "signin" |
        "check" | "cancel" | "signout"}; signin answers with the page to open and the code both sides show."""
        import ken_account
        if ken_account.hosted():
            return _json({"error": "not found"}, 404)
        if request.method == "GET":
            run = ken_account.refresh if request.query.get("fresh") else ken_account.view
        else:
            run = {"signin": ken_account.start, "check": ken_account.check, "cancel": ken_account.cancel,
                   "signout": ken_account.signout}.get(str((await self._body(request)).get("action", "")))
            if run is None:
                return _json({"error": "invalid"}, 400)
        view = await asyncio.to_thread(run)
        if run is not ken_account.view:
            self._account_changed()
        # Apps whose sign-in is open in their browser (_watch_app): Settings waits on this, asking nobody else.
        return _json({**view, "watching": sorted(self._app_watches)})

    async def account_apps(self, request):
        """Settings → Apps on their own computer: the site's Apps list, Connect and Disconnect for their account,
        asked with this computer's token (never in the browser). Logos come through here too (app_logo)."""
        import ken_account
        if ken_account.hosted():
            return _json({"error": "not found"}, 404)
        what = request.match_info.get("what", "")
        b = await self._body(request) if request.method == "POST" else {}
        try:
            if request.method == "GET" and not what:
                q = request.query.get("q", "")[:60]
                data = await asyncio.to_thread(ken_account.apps, "GET", "?q=" + urllib.parse.quote(q) if q else "")
                for a in [*(data.get("apps") or []), *(data.get("connected") or []), *(data.get("reconnect") or [])]:
                    if isinstance(a, dict) and re.fullmatch(r"[a-z0-9_-]{1,60}", str(a.get("slug", ""))):
                        a["logo"] = f"/app-logos/{a['slug']}"
                return _json(data)
            if request.method == "POST" and what == "connect":
                slug = str(b.get("app", ""))
                if not re.fullmatch(r"[a-z0-9_-]{1,60}", slug):
                    return _json({"error": "invalid"}, 400)
                data = await asyncio.to_thread(ken_account.apps, "POST", "/connect", {"app": slug})
                if not str(data.get("url", "")).startswith("https://"):
                    return _json({"error": "Couldn't start connecting just now. Try again."}, 502)
                self._watch_app(slug, str(b.get("name") or slug)[:80])
                return _json({"url": data["url"]})
            if request.method == "POST" and what == "disconnect":
                account = str(b.get("id", ""))
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", account):
                    return _json({"error": "invalid"}, 400)
                data = await asyncio.to_thread(ken_account.apps, "POST", "/disconnect", {"id": account})
                self._account_changed()
                return _json(data)
            if request.method == "POST" and what == "watch":  # `ken --apps <app>` gave them a Connect link (apps.py)
                slug = str(b.get("slug", ""))
                if not re.fullmatch(r"[a-z0-9_-]{1,60}", slug):
                    return _json({"error": "invalid"}, 400)
                self._watch_app(slug, str(b.get("name") or slug)[:80])
                return _json({"ok": True})
        except ken_account.SignedOut:
            self._account_changed()
            return _json({"error": "signed_out"}, 401)
        except ken_account.SiteSaid as e:
            if e.status in (402, 409):  # their plan changed under us: Settings shows where apps stand now
                await asyncio.to_thread(ken_account.refresh)
                self._account_changed()
            return _json({"error": str(e), "apps": e.said.get("apps")}, e.status if e.status in (402, 404, 409) else 502)
        except Exception:  # noqa: BLE001
            return _json({"error": "Couldn't reach your Ken account just now. Try again in a minute."}, 502)
        return _json({"error": "not found"}, 404)

    def _watch_app(self, slug: str, name: str) -> None:
        """They're off to an app's sign-in in their browser, and nobody tells this computer when they're done (the
        site tells a cloud Ken: app_connected). So look: when the app gains an account, Ken hears as it would there.
        One watch per app, a look every few seconds, given up after WATCH_APP_S."""
        again = slug in self._app_watches
        self._app_watches[slug] = time.monotonic() + WATCH_APP_S  # asked again (a second link): the watch runs on
        if again:
            return

        async def look():
            import apps
            try:
                def count():
                    return sum(len(a.get("account_list") or a.get("accounts") or []) for a in apps.fetch().get("connected") or [] if a.get("slug") == slug)
                before = await asyncio.to_thread(count)
                while time.monotonic() < self._app_watches.get(slug, 0):
                    await asyncio.sleep(WATCH_APP_EVERY_S)
                    try:
                        now = await asyncio.to_thread(count)
                    except Exception:  # noqa: BLE001 - the site missed one look
                        continue
                    if now > before:
                        _APPS_KEPT.clear()
                        await self.engine.app_connected(slug, name)
                        return
            except Exception:  # noqa: BLE001 - Ken still sees it connected in its next message's note
                pass
            finally:
                self._app_watches.pop(slug, None)
        self._spawn(look())

    async def app_logo(self, request):
        """An app's logo for Settings → Apps on their own computer, from the site (this page loads pictures only from
        here), kept on disk for a week."""
        import ken_account
        slug = request.match_info["slug"]
        if ken_account.hosted() or not re.fullmatch(r"[a-z0-9_-]{1,60}", slug):
            raise web.HTTPNotFound()
        kept = self.engine.home / "cache" / "app-logos" / slug
        note = kept.with_suffix(".type")

        def get() -> tuple[bytes, str]:
            try:
                if time.time() - kept.stat().st_mtime < 7 * 86400:
                    return kept.read_bytes(), note.read_text()
            except OSError:
                pass
            req = urllib.request.Request(f"{ken_account.site()}/app-logos/{slug}", headers={"User-Agent": "Ken"})
            with urllib.request.urlopen(req, timeout=15) as r:
                body, kind = r.read(2_000_000), r.headers.get("Content-Type", "")
            if not re.match(r"image/(svg\+xml|png|jpeg|webp|gif)", kind):
                raise OSError("not a picture")
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_bytes(body)
            note.write_text(kind)
            return body, kind
        try:
            body, kind = await asyncio.to_thread(get)
        except Exception:  # noqa: BLE001
            raise web.HTTPNotFound() from None
        # Only ever shown as a picture, and this makes sure an SVG from elsewhere can't run anything.
        return web.Response(body=body, headers={"Content-Type": kind, "Cache-Control": "private, max-age=604800", "X-Content-Type-Options": "nosniff",
                                                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})

    async def phone_handoff(self, request):
        """Send the code from your phone: start (POST), confirm the bot it sent (POST …/confirm), or stop (DELETE)."""
        if not self.phone:
            return _json({"error": "Ken on your phone isn't available here."}, 400)
        try:
            if request.method == "DELETE":
                return _json(await self.phone.handoff.stop())
            if request.path.endswith("/confirm"):
                return _json(await self.phone.handoff.confirm())
            return _json(await self.phone.handoff.start())
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)

    async def command(self, request):
        """Run a slash command owned by the host (e.g. bot.py's /model, /coffee)."""
        b = await self._body(request)
        name, _, arg = str(b.get("text", "")).strip().lstrip("/").partition(" ")
        run = self.commands.get(name.lower())
        if run is None:
            return _json({"error": f"Unknown command /{name}"}, 404)
        result = run(arg)
        if asyncio.iscoroutine(result):
            result = await result
        return _json(result if isinstance(result, dict) else {"reply": str(result)})

    async def chats(self, request):
        return _json(self.engine.chats_list())

    async def library(self, request):
        items = []
        for pid, name in [(HOME, "Ken"), *[(p["id"], p["name"]) for p in self.engine.list_agents()]]:
            items.extend({**f, "project": pid, "project_name": name} for f in self.engine.list_files(pid))
        return _json(sorted(items, key=lambda f: -f["mtime"])[:100])

    async def preview(self, request):
        try:
            path = self.engine.file_path(self._pid(request), request.match_info["name"])
        except KeyError:
            raise web.HTTPNotFound()
        if path.suffix.lower() not in {".txt", ".md", ".csv", ".json", ".log", ".py", ".js", ".css", ".html"}:
            return _json({"error": "This file can be downloaded to open."}, 400)
        with path.open("r", errors="replace") as f:
            text = f.read(100001)
        return _json({"text": text[:100000], "truncated": len(text) > 100000})

    async def apps_mcp(self, request):
        """Ken's apps tools, on their way to the host's apps server (KEN_APPS_MCP_URL): a file on this computer named
        in a call becomes what the tool can take (apps_files.py), so no AI has to work out how. Everything else passes
        through as it is, answers streamed back."""
        import aiohttp
        import apps_files
        url, token = os.environ.get("KEN_APPS_MCP_URL", ""), os.environ.get("KEN_APPS_MCP_TOKEN", "")
        if not apps_files_safe(url) or not token:
            return _json({"error": "no apps server"}, 404)
        body = await request.read()
        if request.method == "POST" and body:
            try:
                msg = json.loads(body)
                if await asyncio.to_thread(apps_files.rewrite, msg):
                    body = json.dumps(msg).encode()
            except ValueError:
                pass
        keep = ("Accept", "Content-Type", "Mcp-Session-Id", "Mcp-Protocol-Version", "Last-Event-ID")
        headers = {k: request.headers[k] for k in keep if k in request.headers}
        headers["Authorization"] = f"Bearer {token}"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=30)) as s:
            async with s.request(request.method, url, data=body or None, headers=headers) as up:
                out = web.StreamResponse(status=up.status, headers={k: v for k, v in up.headers.items()
                                                                     if k.lower() in ("content-type", "mcp-session-id", "cache-control")})
                await out.prepare(request)
                async for chunk in up.content.iter_any():
                    await out.write(chunk)
                await out.write_eof()
                return out

    async def new_chat(self, request):
        b = await self._body(request)
        try:
            p = self.engine.create_agent(
                str(b.get("name", "")), str(b.get("path", "")), str(b.get("context", "")), str(b.get("blurb", "")),
                backend=b.get("backend"), skills=b.get("skills"),
            )
        except ValueError as e:
            return _json({"error": str(e)}, 400)
        if b.get("setup"):
            self._spawn(self.engine.setup_agent(p["id"]))  # it reads what it's for and sets itself up
        return _json(p)

    async def chat(self, request):
        pid = self._pid(request)
        # Ken speaks first once a brain is connected and (in the cloud) how it thinks is settled. (Telegram, set up
        # later in Settings, greets on Start.)
        greeting = pid == HOME and self.engine.new_install() and self._brain_connected(pid) and not self._asking_ai()
        if greeting:
            self._release_first_task()
            self._spawn(self.engine.first_contact())  # Ken speaks first, the same as on the phone
        view = self.engine.chat_view(pid)
        if greeting and not view.get("messages"):
            view["busy"] = True  # its first words are on the way: show Ken typing, not the empty-chat suggestions
        return _json(view)

    async def open_chat(self, request):
        pid = self._pid(request)
        if self._brain_connected(pid) and not self._asking_ai():
            self._spawn(self.engine.on_open(pid))
        return _json({"ok": True})

    async def warm_chat(self, request):
        # Start the existing CLI session without generating a greeting or a turn.
        pid = self._pid(request)
        if self._brain_connected(pid) and not self._asking_ai():
            self._spawn(self.engine.warm(pid))
        return _json({"ok": True})

    def _asking_ai(self) -> bool:
        """The first screen is asking how Ken should think: nothing starts (and no credits are used) until they choose."""
        return bool(self.setup and getattr(self.setup, "ask_ai", None) and self.setup.ask_ai())

    async def _choose_ai(self, ai: str) -> dict:
        result = self.setup.choose_ai(ai)
        if ai == "credits" and self.engine.backend(HOME) != "claude":
            await self.engine.set_runtime(HOME, backend="claude")  # Ken AI credits run on Claude
        return result

    def _release_first_task(self) -> None:
        """The welcome's first task, held while they chose how Ken thinks (post_message), goes to Ken once: when they
        choose, or on the next look at the chat if that was missed (a restart, a lost answer). Not once Ken has spoken."""
        if self._first_task_released or self._asking_ai():
            return
        row = self.engine.db.execute(
            "SELECT data FROM events WHERE project=? AND type='message' AND json_extract(data, '$.held') LIMIT 1", (HOME,)).fetchone()
        if not row or self.engine.db.execute(
                "SELECT 1 FROM events WHERE project=? AND type='message' AND json_extract(data, '$.role')='ken' LIMIT 1", (HOME,)).fetchone():
            return
        self._first_task_released = True
        held = json.loads(row["data"])
        from engine import clean_library
        self._spawn(self.engine.send_message(HOME, held.get("text", ""), held.get("files") or [], log_user=False, via="app",
                                             steer=True, library=clean_library(held.get("library"))))

    def _brain_connected(self, pid):
        if not self.setup:
            return True
        status = self.setup.status()
        return status.get("providers", {}).get(self.engine.backend(pid), status).get("connected", False)

    async def chat_runtime(self, request):
        pid = self._pid(request)
        if request.method == "PUT":
            b = await self._body(request)
            try:
                if b.get("ai") in ("credits", "claude") and self.setup is not None:
                    # The top bar's switch to Ken AI credits, or off them to their own Claude (with its model, if any).
                    await use_ai(self.engine, self.setup, b["ai"], pid)
                    if b["ai"] == "claude" and b.get("model") is not None:
                        await self.engine.set_runtime(pid, backend="claude", model=b.get("model"))
                    self.engine.broadcast("chat.runtime", pid, backend="claude")
                else:
                    await self.engine.set_runtime(pid, backend=b.get("backend"), model=b.get("model"))
            except ValueError as exc:
                return _json({"error": str(exc)}, 400)
        else:
            self.engine.back_if_reset()
        return _json(await self.engine.runtime(pid))

    async def model_catalog(self, request):
        names = list(self.engine.brains)
        choices = await asyncio.gather(*(self.engine.model_choices(name) for name in names)) if self.engine.model_choices else [[] for _ in names]
        return _json(dict(zip(names, choices)))

    async def plan_limits(self, request):
        """Their own Claude and ChatGPT plans' limits, as last read from replies (costs no AI calls)."""
        return _json(self.engine.plan_limits() if self.engine.plan_limits else {})

    async def post_message(self, request):
        pid = self._pid(request)
        if self.engine.is_off():
            return _json({"error": "Ken is off. Turn it on to talk to it."}, 409)
        if not self._brain_connected(pid):
            return _json({"error": f"Connect {self.engine.backend(pid).capitalize()} in Settings → AI accounts first."}, 400)
        b = await self._body(request)
        text = str(b.get("text", "")).strip()
        files = [str(f) for f in b.get("files", []) if isinstance(f, str)]
        from engine import clean_library
        library = clean_library(b.get("library"))
        if not text and not files and not library:
            return _json({"error": "empty message"}, 400)
        client_id = b.get("client_id", "")
        if not isinstance(client_id, str) or len(client_id) > 100:
            return _json({"error": "invalid message identifier"}, 400)
        # A retry after a lost response must not start the same work twice.
        if client_id:
            row = self.engine.db.execute(
                "SELECT id, ts, data FROM events WHERE project=? AND type='message' AND json_extract(data, '$.client_id')=? LIMIT 1",
                (pid, client_id),
            ).fetchone()
            if row:
                return _json({"ok": True, "message": {"id": row["id"], "ts": row["ts"], "project": pid, **json.loads(row["data"])}})
        voice = b.get("voice")
        extra = {"client_id": client_id} if client_id else {}
        if library:
            extra["library"] = library
        if voice is not None:
            if not text:
                return _json({"error": "No words were detected. Your recording has not been sent to Ken."}, 422)
            import math
            if not isinstance(voice, dict) or not isinstance(voice.get("peaks"), list) or len(voice["peaks"]) > 360:
                return _json({"error": "invalid voice note"}, 400)
            seconds = voice.get("seconds", 0)
            if not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or not 0 <= seconds <= 86400:
                return _json({"error": "invalid voice duration"}, 400)
            if any(not isinstance(p, (int, float)) or not math.isfinite(p) or not 0 <= p <= 1 for p in voice["peaks"]):
                return _json({"error": "invalid voice waveform"}, 400)
            extra["voice"] = {"seconds": seconds, "peaks": voice["peaks"]}
        if pid == HOME and self._asking_ai():
            if client_id == FIRST_TASK:
                # The welcome's first task arrives before they've picked how Ken thinks: it waits in the chat and
                # goes to Ken the moment they choose (_release_first_task), on what they chose.
                return _json({"ok": True, "message": self.engine.log_message(pid, "you", text, files=files, via="app", held=True, **extra)})
            await self._choose_ai("credits")  # wrote without choosing (an app without the screen): Ken AI credits
        # Said into their Ken stick and carried here by the phone app (Bluetooth): Ken is told so, exactly as for a
        # stick on Wi-Fi (stick.py), and answers short. An app that doesn't say so sends a message like any other.
        via = "stick" if b.get("via") == "stick" else "app"
        message = self.engine.log_message(pid, "you", text, files=files, via=via, **extra)
        self._release_first_task()
        # A voice note's files are its recording and anything attached with it: Ken gets them all, and knows the
        # recording is the note it already has in words (see send_message).
        self._spawn(self.engine.send_message(pid, text, files, log_user=False, via=via, steer=True, library=library,
                                             message_id=message["id"]))
        return _json({"ok": True, "message": message})

    async def retry(self, request):
        pid = self._pid(request)
        if not self._brain_connected(pid):
            return _json({"error": f"Connect {self.engine.backend(pid).capitalize()} in Settings → AI accounts first."}, 400)
        work = self.engine.retry_last(pid)
        if work is None:
            return _json({"error": "There's nothing to try again."}, 409)
        self._spawn(work)
        return _json({"ok": True})

    async def stop(self, request):
        return _json({"stopped": await self.engine.stop_chat(self._pid(request))})

    async def send_now(self, request):
        """Send now on a Queued message: Ken stops its current step and reads what's waiting."""
        return _json({"sent": await self.engine.send_now(self._pid(request))})

    async def upload(self, request):
        """Dropped files land in the chat's folder and Ken looks at them right away."""
        pid = self._pid(request)
        reader = await request.multipart()
        saved = []
        while True:
            part = await reader.next()
            if part is None:
                break
            if not part.filename:
                continue
            # Arrives under a hidden name and takes its real one only once it's all here, in one step: Ken, already
            # working in this chat, saw a clip half-arrived ("only about 7 MB reached me", owner, 2026-12-03).
            temp = self._pieces(pid) / f"{secrets.token_hex(8)}.arriving"
            size = 0
            try:
                with open(temp, "wb") as f:
                    while chunk := await part.read_chunk(1 << 16):
                        size += len(chunk)
                        if size > MAX_UPLOAD:
                            raise web.HTTPRequestEntityTooLarge(max_size=MAX_UPLOAD, actual_size=size)
                        f.write(chunk)
                dest = self.engine.new_file_path(pid, part.filename)
                temp.replace(dest)
                read_only(dest)
            except BaseException:
                temp.unlink(missing_ok=True)
                raise
            saved.append(dest.name)
            self._watchable(pid, dest)
        if saved and request.query.get("attach") != "1":
            self._spawn(self.engine.files_dropped(pid, saved))  # dropped: Ken looks right away
        return _json({"saved": saved})

    def _pieces(self, pid: str) -> Path:
        d = self.engine.files_dir(pid) / PIECE_DIR
        d.mkdir(parents=True, exist_ok=True)
        return d

    async def upload_start(self, request, pid: str | None = None):
        """A big file, sent in pieces: say its name and size first. Refused up front if it won't fit."""
        pid = pid or self._pid(request)
        b = await self._body(request)
        name, size = b.get("name"), b.get("size")
        if not isinstance(name, str) or not name or not isinstance(size, int) or size <= 0:
            return _json({"error": "That file couldn't be read."}, 400)
        if size > MAX_PIECED:
            return _json({"error": f"{name} is too big (the limit is {MAX_PIECED // 1024 ** 3} GB per file)."}, 413)
        d = self._pieces(pid)
        for old in d.glob("*"):  # pieces of uploads abandoned a day ago or more
            try:
                if time.time() - old.stat().st_mtime > 86400:
                    old.unlink()
            except OSError:
                pass
        free = shutil.disk_usage(d).free
        if size + 200 * 1024 ** 2 > free:  # room for the file and a little to work with
            gb = lambda n: f"{n / 1024 ** 3:.1f} GB"
            return _json({"error": f"Not enough space for {name}: it needs {gb(size)} and {gb(free)} is free. "
                                   "Ask Ken to clear old videos, or move up a plan for more room."}, 507)
        uid = secrets.token_hex(8)
        (d / f"{uid}.json").write_text(json.dumps({"name": name, "size": size}))
        (d / f"{uid}.part").write_bytes(b"")
        return _json({"id": uid})

    def _piece_meta(self, pid: str, uid: str):
        if not re.fullmatch(r"[0-9a-f]{16}", uid or ""):
            raise web.HTTPNotFound(text="no such upload")
        d = self._pieces(pid)
        meta, part = d / f"{uid}.json", d / f"{uid}.part"
        if not meta.exists() or not part.exists():
            raise web.HTTPNotFound(text="no such upload")
        return json.loads(meta.read_text()), meta, part

    async def upload_piece(self, request, pid: str | None = None):
        """The next piece, at ?offset= (what's already here). A piece sent twice is ignored, not doubled."""
        pid = pid or self._pid(request)
        info, _, part = self._piece_meta(pid, request.match_info["uid"])
        try:
            offset = int(request.query.get("offset", "-1"))
        except ValueError:
            offset = -1
        have = part.stat().st_size
        if offset != have:
            data = await request.read()  # drain it; tell the browser where to carry on
            return _json({"received": have})
        size = have
        # While a piece comes in Ken isn't quiet: no restart for an update in the middle of someone's video.
        arriving = object()
        UPLOADS.add(arriving)
        try:
            with open(part, "ab") as f:
                while chunk := await request.content.read(1 << 16):
                    size += len(chunk)
                    if size > info["size"]:
                        f.truncate(have)
                        return _json({"error": "The file sent more than it said it would."}, 400)
                    f.write(chunk)
        finally:
            UPLOADS.discard(arriving)
        return _json({"received": size})

    async def upload_finish(self, request, pid: str | None = None, attach: bool = False):
        """All pieces are here: the file takes its place in the chat like any upload."""
        pid = pid or self._pid(request)
        info, meta, part = self._piece_meta(pid, request.match_info["uid"])
        if part.stat().st_size != info["size"]:
            return _json({"error": "Part of the file is missing. Try attaching it again."}, 409)
        dest = self.engine.new_file_path(pid, info["name"])
        part.replace(dest)
        read_only(dest)
        meta.unlink(missing_ok=True)
        self._watchable(pid, dest)
        if not attach and request.query.get("attach") != "1":
            self._spawn(self.engine.files_dropped(pid, [dest.name]))
        return _json({"saved": [dest.name]})

    async def attach_paths(self, request):
        """Files picked in the Mac app arrive as paths on this computer: copied into the chat's folder."""
        pid = self._pid(request)
        paths = (await self._body(request)).get("paths")
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
            return _json({"error": "Pick at least one file."}, 400)
        saved = []
        for p in paths:
            src = Path(p).expanduser()
            if not src.is_file():
                return _json({"error": f"{src.name} isn't a file Ken can attach."}, 400)
            if src.stat().st_size > MAX_UPLOAD:
                return _json({"error": f"{src.name} is too big to attach."}, 413)
            dest = self.engine.new_file_path(pid, src.name)
            await asyncio.to_thread(shutil.copyfile, src, dest)
            read_only(dest)
            saved.append(dest.name)
        if request.query.get("attach") != "1":
            self._spawn(self.engine.files_dropped(pid, saved))
        return _json({"saved": saved})

    async def open_file(self, request):
        """A file named in the chat: where it is, so the Mac app can open it."""
        data = await request.json()
        try:
            path = self.engine.shared_file(str(data.get("path", "")))
        except KeyError:
            return _json({"error": "Ken can't find that file any more."}, 404)
        return _json({"path": str(path), "name": path.name, "folder": path.is_dir()})

    async def shared_file(self, request):
        """The same file for a browser, which can't open it in an app: shown or downloaded."""
        try:
            path = self.engine.shared_file(request.query.get("path", ""))
        except KeyError:
            raise web.HTTPNotFound()
        if not path.is_file():
            raise web.HTTPNotFound()
        if "preview" in request.query:
            path = self._stored(await self._preview(path), [request.query.get("path", "")])
        return self._serve(path, download="download" in request.query)

    async def canvas_page(self, request):
        """A page Ken drew (canvas.py), as data the chat shows walled in: never served as a page itself."""
        import canvas
        try:
            page = canvas.read(self.engine.home, request.match_info["cid"])
        except KeyError:
            return _json({"error": "This canvas is gone."}, 404)
        return _json({"html": page})

    async def canvas_frame(self, request):
        """The same page on an address of its own, for the web app's frame (a page written into a frame would take on
        the app's own rules, which stop its scripts): walled in by the browser, framed only by Ken's app."""
        import canvas
        try:
            page = canvas.read(self.engine.home, request.match_info["cid"])
        except KeyError:
            return web.Response(text="This canvas is gone.", status=404, content_type="text/plain")
        return web.Response(text=page, content_type="text/html", headers={
            "Content-Security-Policy": canvas.PAGE_POLICY, "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer", "Cache-Control": "private, max-age=3600"})

    async def reel_shared(self, request):
        """A reel preview link sent before previews were removed (2026-12-02): the site shows "this link has expired"."""
        return _json({"error": "This link has expired."}, 404)

    PREVIEW_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
    # Where a reply names a file: `in code`, a [link](target), or a bare path (the same places the apps look).
    NAMED_RE = re.compile(r"`([^`\n]+)`|\]\(<?([^()<>\n]+?)>?\)|((?:~|/)[^\s`'\"()<>\]]+)")

    async def _start_warming(self, app) -> None:
        self._warmer = asyncio.create_task(self._warm_previews())

    def _videos_named(self, text: str) -> list[tuple[Path, list[str]]]:
        """The videos a reply names, each with how the reply named it (the apps ask for it by that name)."""
        found: dict[Path, list[str]] = {}
        for m in self.NAMED_RE.finditer(text or ""):
            ref = next(g for g in m.groups() if g).strip().rstrip(".,;:!?")
            if Path(ref).suffix.lower() not in self.PREVIEW_SUFFIXES:
                continue
            try:
                path = self.engine.shared_file(ref)
            except KeyError:
                continue
            if path.is_file() and (path in found or len(found) < 3):
                found.setdefault(path, [])
                if ref not in found[path]:
                    found[path].append(ref)
        return list(found.items())

    async def _warm_previews(self) -> None:
        """A video Ken names in a reply gets its watching copy made right then, not when someone first presses play: by
        the time the phone shows the reel, it starts at once."""
        q = self.engine.subscribe()
        try:
            while True:
                event = await q.get()
                if event.get("type") != "message" or event.get("role") == "you":
                    continue
                for path, refs in self._videos_named(str(event.get("text") or "")):
                    self._spawn(self._warm(path, refs))
                    self._spawn(self._keep(path))
        finally:
            self.engine.unsubscribe(q)

    def _watchable(self, pid: str, video: Path) -> None:
        """A video they just uploaded gets its watching copy made now, like one Ken names. It was made on the first
        play: a big clip from a camera takes a minute or more, and the phone showed a spinner on black, then gave up
        (a 391 MB clip, owner, 2026-12-09)."""
        if self._preview_key(video):
            self._spawn(self._warm(video, [f"chat:{pid}/{video.name}"]))

    async def _keep(self, path: Path) -> None:
        """A video Ken sent them goes into their Library too (keeper.py), so every version they saw is kept."""
        import keeper
        import library
        if library.site() and time.time() >= self._store_off_until:
            await asyncio.to_thread(keeper.save_made, self.engine.home, path, log)

    async def _warm(self, path: Path, refs: list[str] | None = None) -> None:
        await self._name_first(path, refs or [])
        async with self._warming:
            try:
                self._stored(await self._preview(path), refs or [])
            except Exception:  # only a head start: the phone asking makes it anyway
                log.debug("preview warm-up failed for %s", path.name, exc_info=True)

    STORED_DAYS = 25  # the site keeps them 30 (ken-hosted previews.ts); past this, check it's still there

    def _stored(self, copy: Path, refs: list[str]) -> Path:
        """Hosted, with their Library on: the watching copy also goes up to the site's storage, so the phone and the web
        play it from there at once, without waking this computer (library.store_watching_copy). In the background; if
        it fails, playing works as before. Returns the copy, for serving."""
        if copy.parent == self.previews and copy.suffix == ".mp4" and time.time() >= self._store_off_until:
            import library
            if library.site():
                self._spawn(self._store(copy, [r for r in refs if r]))
        return copy

    async def _name_first(self, path: Path, refs: list[str]) -> None:
        """Before making the copy: the site's name for this video points at the version Ken just named, so a re-edit at
        the same path never plays the old copy (until the new one is up, it plays from here, as before)."""
        import library
        key = self._preview_key(path)
        if not refs or not key or time.time() < self._store_off_until or not library.site():
            return
        try:
            if set(refs) <= set(json.loads((self.previews / f"{key}.stored").read_text()).get("refs", [])):
                return
        except (OSError, ValueError):
            pass
        try:
            await asyncio.to_thread(library.name_watching_copy, key, refs)
        except library.Off:
            self._store_off_until = time.time() + 3600
        except Exception:
            log.debug("naming the watching copy of %s failed", path.name, exc_info=True)

    async def _store(self, copy: Path, refs: list[str]) -> None:
        import library
        marker = copy.with_suffix(".stored")
        try:
            was = json.loads(marker.read_text())
        except (OSError, ValueError):
            was = {}
        fresh = time.time() - was.get("at", 0) < self.STORED_DAYS * 86400
        named = set(was.get("refs", []))
        if fresh and set(refs) <= named:
            return
        async with self._storing:
            try:
                await asyncio.to_thread(library.store_watching_copy, copy, refs, not fresh)
            except library.Off:
                self._store_off_until = time.time() + 3600
                return
            except Exception:
                log.debug("storing the watching copy of %s failed", copy.name, exc_info=True)
                return
        marker.write_text(json.dumps({"at": was["at"] if fresh else time.time(), "refs": sorted(named | set(refs))[-20:]}))

    def _preview_key(self, path: Path) -> str | None:
        """The watching copy's name: one per version of the file. None when it gets none (not a video, no ffmpeg)."""
        if path.suffix.lower() not in self.PREVIEW_SUFFIXES or not shutil.which("ffmpeg"):
            return None
        import hashlib
        st = path.stat()
        return hashlib.sha256(f"{path}:{st.st_mtime_ns}:{st.st_size}".encode()).hexdigest()[:20]

    async def _preview(self, path: Path) -> Path:
        """A video's watching copy (?preview=1): what Telegram does, for the app and the web. Full-quality originals are
        big and often not saved streaming-ready, so a phone couldn't play them; this copy is at most 1280 px on its long
        side, H.264, streaming-ready, a few MB. Made once per version of the file, then kept a week. A video that already
        plays on a phone (_plays_as_is: Ken's own reels) isn't encoded again, only repacked, which takes under a second.
        Saving or sharing still gets the original. A file that isn't a video, or that ffmpeg can't read, is served as is."""
        key = self._preview_key(path)
        if not key:
            return path
        out = self.previews / f"{key}.mp4"
        async with self._preview_locks.setdefault(key, asyncio.Lock()):
            if out.exists():
                return out
            self.previews.mkdir(parents=True, exist_ok=True)
            for old in [*self.previews.glob("*.mp4"), *self.previews.glob("*.jpg")]:  # a week unwatched: gone (remade on demand)
                if time.time() - old.stat().st_atime > 7 * 86400:
                    old.unlink(missing_ok=True)
                    old.with_suffix(".stored").unlink(missing_ok=True)
            part = out.with_suffix(".part.mp4")
            info = await self._probe(path)
            if self._plays_as_is(path, info) and not await self._ffmpeg(
                    ["-i", str(path), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", str(part)], part, 120):
                part.replace(out)
                return out
            try:
                long = float((info.get("format") or {}).get("duration") or 0)
            except ValueError:
                long = 0.0
            self._making[key] = 0.0  # waiting for the encoder, then how much of the video is done (watching)
            try:
                async with self._encoding:
                    err = await self._ffmpeg(
                        ["-i", str(path),
                         "-vf", "scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2",
                         "-c:v", "libx264", "-preset", "veryfast", "-crf", "27", "-pix_fmt", "yuv420p",
                         "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(part)], part, 300,
                        (lambda seconds: self._making.__setitem__(key, min(1.0, seconds / long))) if long > 0 else None)
            finally:
                self._making.pop(key, None)
            if err:
                log.warning("video preview failed for %s: %s", path.name, err[-300:])
                self._no_copy.add(key)
                return path
            part.replace(out)
            return out

    @staticmethod
    async def _ffmpeg(args: list[str], out: Path, timeout: float, progress: Callable[[float], None] | None = None) -> str:
        """One ffmpeg run that writes `out`. Returns "" when it made it, else why not (and leaves nothing behind).
        `progress` hears how many seconds of the video are written so far, as it goes."""
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-v", "error", *(["-nostats", "-progress", "pipe:1"] if progress else []), *args,
            stdout=asyncio.subprocess.PIPE if progress else asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)

        async def run() -> bytes:
            async def told():
                async for line in proc.stdout:
                    name, _, value = line.decode(errors="replace").strip().partition("=")
                    if name == "out_time_us" and value.isdigit():
                        progress(int(value) / 1e6)
            err, _ = await asyncio.gather(proc.stderr.read(), told() if progress else asyncio.sleep(0))
            await proc.wait()
            return err

        try:
            err = await asyncio.wait_for(run(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            out.unlink(missing_ok=True)
            return "took too long"
        if proc.returncode != 0 or not out.exists() or not out.stat().st_size:
            out.unlink(missing_ok=True)
            return (err or b"").decode(errors="replace") or "nothing written"
        return ""

    AS_IS_LONG_SIDE = 1920  # a reel Ken renders is 1080 x 1920
    AS_IS_BITS = 8_000_000  # per second: Ken's reels are 4 to 5 Mbps, a phone camera's clips are well over
    AS_IS_BYTES = 90 * 1024 * 1024  # the site keeps copies under 95 MB (ken-hosted previews.ts)

    async def _probe(self, path: Path) -> dict:
        """What ffprobe says the video is (its streams, and its length and bitrate); {} when it can't say."""
        if not shutil.which("ffprobe"):
            return {}
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,pix_fmt,width,height:format=bit_rate,duration",
                "-of", "json", str(path), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            try:
                raw, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
            except asyncio.TimeoutError:
                proc.kill()
                return {}
            info = json.loads(raw or b"{}")
            return info if isinstance(info, dict) else {}
        except (OSError, ValueError):
            return {}

    def _plays_as_is(self, path: Path, info: dict) -> bool:
        """Whether a phone plays this video the way it is: H.264, 8-bit 4:2:0, AAC sound or none, no bigger than a reel
        Ken renders. Then its watching copy is the same pictures and sound, repacked streaming-ready, not encoded again:
        four reels named in one reply were four encoders running beside Ken's own rendering, minutes each, and the phone
        showed a spinner on black and gave up (owner, 2026-12-09). Anything else, or any doubt: encoded, as before."""
        try:
            if path.stat().st_size > self.AS_IS_BYTES:
                return False
            streams = info.get("streams") or []
            videos = [s for s in streams if s.get("codec_type") == "video"]
            sounds = [s for s in streams if s.get("codec_type") == "audio"]
            return (len(videos) == 1 and videos[0].get("codec_name") == "h264" and videos[0].get("pix_fmt") in ("yuv420p", "yuvj420p")
                    and 0 < max(int(videos[0].get("width") or 0), int(videos[0].get("height") or 0)) <= self.AS_IS_LONG_SIDE
                    and all(s.get("codec_name") == "aac" for s in sounds[:1])
                    and 0 < int((info.get("format") or {}).get("bit_rate") or 0) <= self.AS_IS_BITS)
        except (OSError, ValueError):
            return False

    def _video_asked(self, request) -> tuple[Path, list[str]]:
        """The video an app means, the two ways the chat has one: ?path= (Ken named it) or ?pid=&name= (a chat's file)."""
        q = request.query
        try:
            if q.get("path"):
                path, refs = self.engine.shared_file(q["path"]), [q["path"]]
            else:
                pid, name = q.get("pid", ""), q.get("name", "")
                if pid != HOME:
                    self.engine.get_agent(pid)
                path, refs = self.engine.file_path(pid, name), [f"chat:{pid}/{name}"]
        except KeyError:
            raise web.HTTPNotFound()
        if not path.is_file() or not self._preview_key(path):
            raise web.HTTPNotFound()
        return path, refs

    async def poster(self, request):
        """A video's picture, for its place in the chat before it plays: one frame, small, made once and kept with the
        watching copy. The apps showed a black box with a spinner there, and loaded every video to draw it."""
        path, _ = self._video_asked(request)
        key = self._preview_key(path)
        out = self.previews / f"{key}.jpg"
        async with self._preview_locks.setdefault(f"{key}.jpg", asyncio.Lock()):
            if not out.exists():
                self.previews.mkdir(parents=True, exist_ok=True)
                part = out.with_suffix(".part.jpg")
                for start in ("0.5", "0"):  # not the very first frame (often black); a clip shorter than that: its first
                    if not await self._ffmpeg(["-ss", start, "-i", str(path), "-frames:v", "1", "-update", "1",
                                               "-vf", "thumbnail=24,scale='min(720,iw)':-2", "-q:v", "5", str(part)], part, 30):
                        break
                else:
                    raise web.HTTPNotFound()
                part.replace(out)
        return web.FileResponse(out, headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})

    async def watching(self, request):
        """Whether a video's watching copy is there to play, for an app about to play it: {ready}, and while it's being
        made {ready: false, share} (how much is done, 0 to 1; 0 while it waits its turn). Asking starts it. So the app
        can say "Getting this video ready… 40%" and wait, instead of a spinner that gives up after 20 seconds."""
        path, refs = self._video_asked(request)
        key = self._preview_key(path)
        if (self.previews / f"{key}.mp4").exists() or key in self._no_copy:
            return _json({"ready": True})
        if key not in self._asked:
            self._asked.add(key)
            self._spawn(self._make(key, path, refs))
        return _json({"ready": False, "share": round(self._making.get(key, 0.0), 2)})

    async def _make(self, key: str, path: Path, refs: list[str]) -> None:
        try:
            self._stored(await self._preview(path), refs)
        except Exception:
            log.debug("watching copy failed for %s", path.name, exc_info=True)
            self._no_copy.add(key)
        finally:
            self._asked.discard(key)

    def _serve(self, path, download=False, kind=web.FileResponse):
        from urllib.parse import quote
        # Active documents must not execute under Ken's authenticated origin.
        inline = not download and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".webm", ".mov", ".mp3", ".wav", ".pdf"}
        return kind(path, headers={
            "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(path.name)}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
        })

    async def download(self, request):
        pid = self._pid(request)
        try:
            path = self.engine.file_path(pid, request.match_info["name"])
        except KeyError:
            raise web.HTTPNotFound()
        if "preview" in request.query and path.is_file():
            path = self._stored(await self._preview(path), [f"chat:{pid}/{request.match_info['name']}"])
        return self._serve(path)

    async def unclear(self, request):
        pid = self._pid(request)
        try:
            await self.engine.unclear_chat(pid)
        except ValueError as exc:
            return _json({"error": str(exc)}, 409)
        return _json(self.engine.chat_view(pid))

    async def reset(self, request):
        pid = self._pid(request)
        try:
            saving = await self.engine.reset_chat(pid, clear=True)
        except ValueError as exc:
            return _json({"error": str(exc)}, 409)
        return _json({**self.engine.chat_view(pid), "saving": saving})

    def _agent(self, request) -> str:
        pid = request.match_info["pid"]
        try:
            self.engine.get_agent(pid)
        except KeyError:
            raise web.HTTPNotFound(text="no such agent")
        return pid

    async def today(self, request):
        return _json(self.engine.today())

    async def agent(self, request):
        return _json(self.engine.agent_view(self._agent(request)))

    async def update_agent(self, request):
        b = await self._body(request)
        try:
            return _json(self.engine.update_agent(self._agent(request), **{k: b.get(k) for k in ("name", "blurb", "path", "model", "emoji", "skills")}))
        except ValueError as e:
            return _json({"error": str(e)}, 400)

    async def remove_agent(self, request):
        """Removes it for good; ?files=delete deletes the files it made too (else they're kept: engine.remove_agent)."""
        try:
            done = await self.engine.remove_agent(self._agent(request), delete_files=request.query.get("files") == "delete")
        except ValueError as e:
            return _json({"error": str(e)}, 400)
        return _json({"ok": True, **done})

    async def agent_files_size(self, request):
        """What the Remove dialog says: how many files it made, their size, and whether they'd go to the Library."""
        pid = self._agent(request)
        size = await asyncio.to_thread(self.engine.agent_files_size, pid)
        library_on = bool(size["count"]) and await asyncio.to_thread(_library_on)
        return _json({**size, "library": library_on})

    async def put_context(self, request):
        pid = self._agent(request)
        self.engine.set_context(pid, str((await self._body(request)).get("text", "")))
        return _json({"ok": True})

    async def about(self, request):
        return _json(self.engine.about(self._pid(request)))

    async def put_about_context(self, request):
        pid = self._pid(request)
        self.engine.set_about_context(pid, str((await self._body(request)).get("text", "")))
        return _json(self.engine.about(pid))

    async def remove_skill(self, request):
        try:
            return _json(self.engine.remove_skill(request.match_info["sid"]))
        except KeyError:
            return _json({"error": "No such skill."}, 404)

    async def switch_skill(self, request):
        try:
            return _json(self.engine.switch_skill(request.match_info["sid"], bool((await self._body(request)).get("on"))))
        except KeyError:
            return _json({"error": "No such skill."}, 404)

    async def skill(self, request):
        try:
            return _json(self.engine.read_skill(request.match_info["sid"]))
        except KeyError:
            return _json({"error": "No such skill."}, 404)

    async def note(self, request):
        pid, name = self._pid(request), request.match_info["name"]
        try:
            if request.method == "GET":
                return _json({"name": name, "text": self.engine.read_note(pid, name)})
            if request.method == "DELETE":
                self.engine.remove_note(pid, name)
            else:
                self.engine.write_note(pid, name, str((await self._body(request)).get("text", "")))
        except KeyError:
            raise web.HTTPNotFound()
        return _json(self.engine.about(pid))

    async def project(self, request):
        """One of their projects (SOUL.md lists them): its page to read, or a new text for it."""
        pid, key = self._pid(request), request.match_info["name"]
        try:
            if pid != HOME:
                raise KeyError(key)
            if request.method == "GET":
                return _json(self.engine.read_project(key))
            self.engine.write_project(key, str((await self._body(request)).get("text", "")))
        except KeyError:
            raise web.HTTPNotFound()
        except ValueError as e:
            return _json({"error": str(e)}, 400)
        return _json(self.engine.about(pid))

    # ---- Tasks: their own to-do list (todo.md in Ken's workspace), and what Ken is doing
    def _tasks(self, todos: dict | None = None) -> dict:
        """What the Tasks card shows: their to-dos, then three read-only lists made from data Ken already keeps:
        background jobs running or waiting to start, jobs paused at a usage limit, and scheduled jobs due today."""
        try:
            out = dict(todos if todos is not None else self.engine.todos())
        except ValueError as e:  # a list that can't be opened here: say why, and still show what is running
            out = {"open": [], "done": [], "open_count": 0, "done_count": 0, "error": str(e)}
        names = {a["id"]: a["name"] for a in self.engine.list_agents()}

        def row(r: dict) -> dict:
            return {"id": r["id"], "title": r["title"], "status": r["status"], "created": r["created"], "started": r["started"],
                    "activity": r["activity"] or "", "resume_at": r.get("resume_at") or 0,
                    "agent": "" if r["project"] == HOME else names.get(r["project"], "")}

        out["running"] = [row(r) for r in sorted(self.engine.list_runs(active=True, limit=TASKS_ROWS), key=lambda r: (r["status"] != "running", r["created"]))]
        out["paused"] = [row(r) for r in self.engine.paused_runs()[:TASKS_ROWS]]
        today = [j for j in (self.jobs[0]() if self.jobs else []) if j.get("on") and j.get("today")]
        out["scheduled"] = sorted(today, key=lambda j: j.get("time", ""))[:TASKS_ROWS]
        return out

    async def tasks(self, request):
        return _json(self._tasks())

    async def projects(self, request):
        """Their projects, each with its number (engine.list_projects): what Home and the Projects page draw."""
        return _json(await asyncio.to_thread(self.engine.list_projects))

    async def todo_change(self, request):
        """One change to the to-do list. POST {text}: add. PATCH <id> {done} or {text}: tick, untick or reword.
        DELETE <id>. Answers with the whole card again, so the screen shows the file as it now is."""
        item = request.match_info.get("item", "")
        if (request.content_length or 0) > TODO_BODY_MAX:
            return _json({"error": "That is too long for one to-do."}, 413)
        b = await self._body(request) if request.method != "DELETE" else {}
        try:
            if request.method == "POST":
                todos = self.engine.change_todo("add", text=str(b.get("text", ""))[:TODO_BODY_MAX])
            elif request.method == "DELETE":
                todos = self.engine.change_todo("remove", item)
            elif "text" in b:
                todos = self.engine.change_todo("edit", item, text=str(b.get("text", ""))[:TODO_BODY_MAX])
            elif "done" in b:
                todos = self.engine.change_todo("tick", item, done=bool(b.get("done")))
            else:
                return _json({"error": "Nothing to change."}, 400)
        except KeyError:
            return _json({"error": "That to-do changed since this page loaded.", **self._tasks()}, 404)
        except ValueError as e:
            return _json({"error": str(e)}, 400)
        return _json(self._tasks(todos))

    async def project_files(self, request):
        """What is in a project's folder, or in a folder inside it (?path=), newest first, a page at a time (?offset=)."""
        q = request.query
        try:
            if self._pid(request) != HOME:
                raise KeyError
            offset = int(q.get("offset", "0") or 0)
            return _json(await asyncio.to_thread(self.engine.list_project_files, request.match_info["name"], q.get("path", ""), offset))
        except ValueError:
            return _json({"error": "That isn't a place in the list."}, 400)
        except KeyError:
            raise web.HTTPNotFound()

    THUMB_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic"}
    THUMB_AS_IS = 150 * 1024  # a picture this small is its own thumbnail
    THUMB_SOURCE_MAX = 60 * 1024 * 1024  # a bigger picture gets none (the row shows a plain icon)
    PICTURE_INLINE_MAX = 40 * 1024 * 1024  # a bigger picture is a download, not something to draw on the page

    async def project_file(self, request):
        """One file from a project's folder (?path=), read-only. ?text=1: a text file's words to read in place, a long
        one cut. ?thumb=1: a picture's small copy for the list, made once per version of the file. Otherwise the file
        itself: pictures, video, sound and PDFs open, everything else downloads (?download=1: always a download)."""
        q = request.query
        try:
            if self._pid(request) != HOME:
                raise KeyError
            if "text" in q:
                return _json(await asyncio.to_thread(self.engine.read_project_file, request.match_info["name"], q.get("path", "")))
            path = self.engine.project_file(request.match_info["name"], q.get("path", ""))
        except KeyError:
            raise web.HTTPNotFound()
        except ValueError as e:
            return _json({"error": str(e)}, 400)
        picture = path.suffix.lower() in self.THUMB_SUFFIXES
        if "thumb" in q:
            if not picture:
                raise web.HTTPNotFound()
            return await self._thumb(path)
        return self._serve(path, download="download" in q or (picture and path.stat().st_size > self.PICTURE_INLINE_MAX))

    async def _thumb(self, path: Path):
        """A picture's small copy (320 px wide at most), kept with the watching copies and cleared with them."""
        import hashlib
        st = path.stat()
        plain = path.suffix.lower() != ".heic"  # a picture any browser draws
        if plain and st.st_size <= self.THUMB_AS_IS:
            return self._serve(path)
        if st.st_size > self.THUMB_SOURCE_MAX or not shutil.which("ffmpeg"):
            if plain and st.st_size <= 20 * self.THUMB_AS_IS:
                return self._serve(path)  # no ffmpeg here: a modest picture is shown as it is
            raise web.HTTPNotFound()
        key = hashlib.sha256(f"{path}:{st.st_mtime_ns}:{st.st_size}".encode()).hexdigest()[:20] + ".thumb.jpg"
        out = self.previews / key
        async with self._preview_locks.setdefault(key, asyncio.Lock()):
            if not out.exists():
                self.previews.mkdir(parents=True, exist_ok=True)
                if time.time() - self._thumbs_swept > 86400:  # a week unseen: gone (remade on demand)
                    self._thumbs_swept = time.time()
                    for old in self.previews.glob("*.thumb.jpg"):
                        try:
                            if time.time() - old.stat().st_atime > 7 * 86400:
                                old.unlink(missing_ok=True)
                        except OSError:
                            pass
                part = out.with_suffix(".part.jpg")
                async with self._thumb_room:  # a folder of pictures asks for many at once
                    failed = await self._ffmpeg(["-i", str(path), "-frames:v", "1", "-update", "1",
                                                 "-vf", "scale='min(320,iw)':-2", "-q:v", "5", str(part)], part, 20)
                if failed or not part.exists():
                    part.unlink(missing_ok=True)
                    raise web.HTTPNotFound()
                part.replace(out)
        return web.FileResponse(out, headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})

    async def put_tools(self, request):
        pid = self._pid(request)
        self.engine.set_tools_use(pid, list((await self._body(request)).get("use", [])))
        return _json(self.engine.about(pid))

    async def export_agent(self, request):
        from urllib.parse import quote

        pid = self._agent(request)
        name = self.engine.get_agent(pid)["name"]
        return web.Response(body=self.engine.export_agent(pid), content_type="application/zip", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name + '.ken-agent.zip')}"})

    async def import_agent(self, request):
        try:
            return _json(self.engine.import_agent(await request.content.read(5 << 20)))
        except ValueError as e:
            return _json({"error": str(e)}, 400)

    async def keys(self, request):
        return _json(self.engine.list_keys(self._pid(request)))

    async def put_key(self, request):
        """A named value ({value}), or a whole file sent as the raw body (?file=1)."""
        pid = self._pid(request)
        try:
            if request.query.get("file") == "1":
                data = await request.content.read(1 << 20)
                return _json(self.engine.set_key_file(pid, request.match_info["name"], data))
            return _json(self.engine.set_key(pid, request.match_info["name"], str((await self._body(request)).get("value", ""))))
        except ValueError as e:
            return _json({"error": str(e)}, 400)

    async def remove_key(self, request):
        try:
            return _json(self.engine.remove_key(self._pid(request), request.match_info["name"]))
        except KeyError:
            raise web.HTTPNotFound()

    async def put_autonomy(self, request):
        pid = self._agent(request)
        b = await self._body(request)
        self.engine.set_autonomy(pid, b.get("alone", []), b.get("ask", []))
        return _json(self.engine.get_autonomy(pid))

    async def start_run(self, request):
        b = await self._body(request)
        pid = self.engine.find_agent(str(b.get("agent") or b.get("project", "")))
        prompt = str(b.get("prompt", "")).strip()
        if not pid or not prompt:
            return _json({"error": "need an agent and what to do"}, 400)
        return _json(self.engine.start_run(pid, str(b.get("title") or prompt.splitlines()[0])[:80], prompt,
                                           model=str(b.get("model") or "")))

    async def get_run(self, request):
        try:
            return _json(self.engine.get_run(request.match_info["rid"]))
        except KeyError:
            raise web.HTTPNotFound()

    async def stop_run(self, request):
        try:
            await self.engine.stop_run(request.match_info["rid"], by="you")
        except KeyError:
            raise web.HTTPNotFound()
        return _json({"ok": True})

    async def resume_run(self, request):
        """A job paused at a usage limit: start it again now."""
        try:
            return _json(self.engine.resume_run(request.match_info["rid"], by="you"))
        except KeyError:
            raise web.HTTPNotFound()
        except ValueError as e:
            return _json({"error": str(e)}, 400)

    async def run_log(self, request):
        """A background job's full log and last known state (joblogs), to read in the app."""
        rid = request.match_info["rid"]
        try:
            run = self.engine._run_row(rid)
        except KeyError:
            raise web.HTTPNotFound()
        logs = self.engine.job_logs
        return _json({"id": rid, "title": run["title"], "status": run["status"], "log": logs.read(rid),
                      "state": logs.state(rid), "path": str(logs.path(rid))})

    async def job_log(self, request):
        """A scheduled job's last run: its log and state."""
        logs = self.engine.job_logs
        jid = logs.latest("job-" + request.match_info["name"] + "-")
        if not jid:
            return _json({"id": "", "log": "", "state": {}, "path": ""})
        return _json({"id": jid, "log": logs.read(jid), "state": logs.state(jid), "path": str(logs.path(jid))})

    async def resolve(self, request):
        b = await self._body(request)
        if b.get("decision") not in ("approve", "skip"):
            return _json({"error": "decision must be approve or skip"}, 400)
        body = b.get("body")
        try:
            a = await self.engine.resolve_approval(request.match_info["aid"], b["decision"], body if isinstance(body, str) else None)
        except KeyError:
            raise web.HTTPNotFound()
        return _json(a)

    async def voice(self, request):
        if self.transcribe is None:
            return _json({"error": "voice isn't available on this Ken"}, 400)
        data = await request.read()
        if not data:
            return _json({"error": "no audio"}, 400)
        # Only the words: the apps save the recording itself in the chat it's sent to. A copy kept here landed in Ken's
        # own chat (with the transcript files next to it) whichever chat it was for.
        suffix = ".m4a" if "mp4" in (request.content_type or "") or "m4a" in (request.content_type or "") else ".webm"
        scratch = Path(tempfile.mkdtemp(prefix="voice-", dir=self.engine.home))
        kept = scratch / f"voice{suffix}"
        kept.write_bytes(data)
        try:
            text = await asyncio.to_thread(self.transcribe, str(kept))
        except (TimeoutError, RuntimeError) as exc:
            log.warning("Voice failed: %s", exc)
            return _json({"error": str(exc)}, 503)
        except Exception:
            log.exception("Voice transcription failed")
            return _json({"error": "Could not transcribe this recording. Try again."}, 500)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        if not text or not text.strip():
            return _json({"error": "Couldn’t make out the words. Your recording is saved; try again."}, 422)
        return _json({"text": text.strip()})

    async def events(self, request):
        ws = web.WebSocketResponse(heartbeat=25)
        await ws.prepare(request)
        self.websockets.add(ws)
        OPEN_PAGES.add(ws)
        if request.headers.get("x-ken-client") == "phone":  # the app closes it when it leaves the screen
            self.phones.add(ws)
        q = self.engine.subscribe()
        await ws.send_json({"type": "hello", "rev": self.rev})

        async def pump():
            while True:
                # A quiet minute still says "ping" every 20 seconds, so the app can tell a live line from one cut
                # silently on the way (a proxy that never passes on the close), and reconnect.
                try:
                    event = await asyncio.wait_for(q.get(), 20)
                except asyncio.TimeoutError:
                    event = {"type": "ping"}
                await ws.send_str(json.dumps(event, default=str))

        pumping = asyncio.create_task(pump())
        try:
            async for msg in ws:
                if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        finally:
            pumping.cancel()
            self.engine.unsubscribe(q)
            self.websockets.discard(ws)
            self.phones.discard(ws)
            OPEN_PAGES.discard(ws)
            await asyncio.gather(pumping, return_exceptions=True)
        return ws

    async def mcp(self, request: web.Request) -> web.Response:
        server = self.shared.get(request.match_info["name"])
        if server is None:
            return web.Response(status=404)
        if request.method != "POST":
            return web.Response(status=405)  # no server-to-client stream; replies come back as plain JSON
        reply = await server.handle(await request.json())
        return web.Response(status=202) if reply is None else web.json_response(reply)

    # -------------------------------------------------------------- lifecycle

    async def shutdown(self, app):
        # An open app window must not hold engine shutdown until aiohttp's
        # request timeout expires. The frontend reconnects to the new engine.
        await asyncio.gather(*(ws.close(code=1001, message=b'Ken is restarting') for ws in list(self.websockets)), return_exceptions=True)
        await asyncio.gather(*(server.close() for server in self.shared.values()), return_exceptions=True)
        if warmer := getattr(self, "_warmer", None):
            warmer.cancel()
        if self.phone_door:
            await self.phone_door.stop()

    def build(self) -> web.Application:
        app = web.Application(middlewares=[self.auth_mw], client_max_size=MAX_UPLOAD)
        app.on_shutdown.append(self.shutdown)
        app.on_startup.append(self._start_warming)
        r = app.router
        r.add_get("/", self.index)
        r.add_get("/login", self.login)
        r.add_get("/api/meta", self.meta)
        r.add_post("/api/power", self.power)
        r.add_get("/api/models", self.model_catalog)
        r.add_get("/api/limits", self.plan_limits)
        r.add_get("/api/engine-update", self.engine_update)
        r.add_put("/api/engine-update", self.engine_update)
        r.add_post("/api/engine-update/back", self.engine_update_back)
        r.add_get("/api/chats", self.chats)
        r.add_get("/api/library", self.library)
        r.add_post("/api/chats", self.new_chat)
        r.add_route("*", "/api/apps-mcp", self.apps_mcp)
        r.add_get("/api/chats/{pid}", self.chat)
        r.add_get("/api/chats/{pid}/runtime", self.chat_runtime)
        r.add_put("/api/chats/{pid}/runtime", self.chat_runtime)
        r.add_post("/api/chats/{pid}/open", self.open_chat)
        r.add_post("/api/chats/{pid}/warm", self.warm_chat)
        r.add_post("/api/chats/{pid}/messages", self.post_message)
        r.add_post("/api/chats/{pid}/stop", self.stop)
        r.add_post("/api/chats/{pid}/now", self.send_now)
        r.add_post("/api/chats/{pid}/retry", self.retry)
        r.add_post("/api/chats/{pid}/files", self.upload)
        r.add_post("/api/chats/{pid}/files/paths", self.attach_paths)
        r.add_post("/api/chats/{pid}/uploads", self.upload_start)
        r.add_put("/api/chats/{pid}/uploads/{uid}", self.upload_piece)
        r.add_post("/api/chats/{pid}/uploads/{uid}/done", self.upload_finish)
        r.add_get("/api/chats/{pid}/files/{name}", self.download)
        r.add_post("/api/open", self.open_file)
        r.add_get("/api/file", self.shared_file)
        r.add_get("/api/canvas/{cid}", self.canvas_page)
        r.add_get("/api/canvas/{cid}/page", self.canvas_frame)
        r.add_get("/api/poster", self.poster)
        r.add_get("/api/watching", self.watching)
        r.add_get("/api/reel-shared/{key}/{path:.*}", self.reel_shared)
        r.add_get("/api/chats/{pid}/preview/{name}", self.preview)
        r.add_post("/api/chats/{pid}/reset", self.reset)
        r.add_post("/api/chats/{pid}/unclear", self.unclear)
        r.add_get("/api/today", self.today)
        r.add_get("/api/agents/{pid}", self.agent)
        r.add_patch("/api/agents/{pid}", self.update_agent)
        r.add_delete("/api/agents/{pid}", self.remove_agent)
        r.add_get("/api/agents/{pid}/files-size", self.agent_files_size)
        r.add_put("/api/agents/{pid}/context", self.put_context)
        r.add_put("/api/agents/{pid}/autonomy", self.put_autonomy)
        r.add_get("/api/agents/{pid}/keys", self.keys)
        r.add_put("/api/agents/{pid}/tools", self.put_tools)
        r.add_get("/api/agents/{pid}/export", self.export_agent)
        r.add_post("/api/agents/import", self.import_agent)
        r.add_get("/api/about/{pid}", self.about)
        r.add_put("/api/about/{pid}/context", self.put_about_context)
        r.add_route("*", "/api/about/{pid}/memory/{name}", self.note)
        r.add_get("/api/about/{pid}/projects/{name:.+}", self.project)
        r.add_put("/api/about/{pid}/projects/{name:.+}", self.project)
        r.add_get("/api/tasks", self.tasks)
        r.add_get("/api/projects", self.projects)
        r.add_post("/api/tasks/todos", self.todo_change)
        r.add_patch("/api/tasks/todos/{item}", self.todo_change)
        r.add_delete("/api/tasks/todos/{item}", self.todo_change)
        r.add_get("/api/about/{pid}/project-files/{name:.+}", self.project_files)
        r.add_get("/api/about/{pid}/project-file/{name:.+}", self.project_file)
        r.add_delete("/api/skills/{sid}", self.remove_skill)
        r.add_get("/api/skills/{sid}", self.skill)
        r.add_put("/api/skills/{sid}", self.switch_skill)
        r.add_put("/api/agents/{pid}/keys/{name}", self.put_key)
        r.add_delete("/api/agents/{pid}/keys/{name}", self.remove_key)
        r.add_post("/api/runs", self.start_run)
        r.add_get("/api/runs/{rid}", self.get_run)
        r.add_post("/api/runs/{rid}/stop", self.stop_run)
        r.add_post("/api/runs/{rid}/resume", self.resume_run)
        r.add_get("/api/runs/{rid}/log", self.run_log)
        r.add_post("/api/approvals/{aid}", self.resolve)
        r.add_post("/api/voice", self.voice)
        r.add_post("/api/onboarding", self.onboarding_facts)
        r.add_get("/api/voice/context", self.voice_context)
        r.add_post("/api/voice/ask", self.voice_ask)
        r.add_post("/api/voice/say", self.voice_say)
        r.add_post("/api/voice/remember", self.voice_remember)
        r.add_post("/api/voice/done", self.voice_done)
        r.add_post("/api/command", self.command)
        r.add_get("/api/setup", self.setup_status)
        r.add_get("/api/connections", self.connections_status)
        r.add_get("/api/jobs", self.jobs_list)
        r.add_patch("/api/jobs/{name}", self.jobs_change)
        r.add_get("/api/jobs/{name}/log", self.job_log)
        r.add_post("/api/feedback", self.send_feedback)
        r.add_post("/api/ui-error", self.ui_error)
        r.add_get("/api/privacy", self.privacy_settings)
        r.add_put("/api/privacy", self.privacy_settings)
        r.add_get("/api/phone", self.phone_status)
        r.add_post("/api/phone", self.phone_change)
        r.add_delete("/api/phone", self.phone_change)
        r.add_get("/api/phone-door", self.phone_door_status)
        r.add_post("/api/phone-door", self.phone_door_change)
        r.add_get("/api/stick", self.stick_status)
        r.add_post("/api/stick", self.stick_change)
        r.add_post("/api/telegram/update", self.telegram_update)
        r.add_post("/api/apps/connected", self.app_connected)
        r.add_post("/api/credits/low", self.credits_low)
        r.add_post("/api/apps/reconnect", self.apps_reconnect)
        r.add_get("/api/telegram-downloads/{key}", self.telegram_download)
        r.add_get("/api/telegram-files/{token}", self.big_file)
        r.add_post("/api/telegram-files/{token}", self.big_file)
        r.add_post("/api/telegram-files/{token}/uploads", self.big_file_upload)
        r.add_put("/api/telegram-files/{token}/uploads/{uid}", self.big_file_upload)
        r.add_post("/api/telegram-files/{token}/uploads/{uid}/done", self.big_file_upload)
        r.add_get("/api/apps", self.apps_list)
        r.add_route("*", "/api/account", self.account)
        r.add_route("*", "/api/account/apps", self.account_apps)
        r.add_post("/api/account/apps/{what}", self.account_apps)
        r.add_get("/app-logos/{slug}", self.app_logo)
        r.add_post("/api/apps/disconnect", self.apps_disconnect)
        r.add_post("/api/apps/refresh", self.apps_refresh)
        r.add_post("/api/phone/handoff", self.phone_handoff)
        r.add_post("/api/phone/handoff/confirm", self.phone_handoff)
        r.add_delete("/api/phone/handoff", self.phone_handoff)
        r.add_post("/api/connections/{kind}", self.connections_change)
        r.add_delete("/api/connections/{kind}", self.connections_change)
        r.add_post("/api/setup", self.setup_action)
        r.add_get("/api/events", self.events)
        r.add_route("*", "/mcp/{name}", self.mcp)
        r.add_get("/{name:.+}", self.static_file)
        return app

    async def start(self, host: str, port: int) -> None:
        self.runner = web.AppRunner(self.build(), access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, host, port).start()
        log.info("app on http://%s:%d (run `ken open` to sign in)", host, port)
