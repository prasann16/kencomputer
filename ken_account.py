"""Ken on their own computer, signed in to their Ken account (kencomputer.dev), so the apps they connect there (Gmail,
Calendar, Instagram and 1,700+ more) work here as they do on their cloud Ken: the same account, the same connections,
the same Apps page. Apps come with Ken Pro; the site checks the plan on every call, and no app or provider key is
ever on this computer: it holds only its own token (account.json, readable by them alone) and asks the site.

Signing in: this computer makes a secret, opens the site with the secret's SHA-256, they say yes there while signed
in, and this computer picks its token up with the secret. Both sides show the same short code.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TIMEOUT = 15
SIGNIN_FOR = 10 * 60  # the site keeps their yes this long
CHECK_EVERY = 10 * 60  # how often the plan is asked again while Ken runs (watch)
FACTS = ("email", "name", "plan", "pro", "apps", "pro_name", "pro_usd", "upgrade_url")

_signin: dict | None = None  # {"verifier", "url", "code", "at"} while a sign-in waits for their yes


def site() -> str:
    return os.environ.get("KEN_SITE", "https://kencomputer.dev").rstrip("/")


def safe_url(url: str) -> bool:
    """https, or this computer itself (a test copy of the site)."""
    return url.startswith("https://") or bool(re.match(r"http://(127\.0\.0\.1|localhost)(:\d+)?(/|$)", url))


def hosted() -> bool:
    """Ken in the cloud: its host already knows whose it is (apps.py); there's no signing in there."""
    return bool(os.environ.get("KEN_KEEPALIVE_TOKEN")) or bool(os.environ.get("KEN_PLATFORM"))


def _path() -> Path:
    return Path(os.environ.get("KEN_HOME", str(Path.home() / ".ken"))) / "account.json"


def load() -> dict:
    try:
        data = json.loads(_path().read_text())
        return data if isinstance(data, dict) and data.get("token") and data.get("site") == site() else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    tmp.replace(path)


def _forget() -> None:
    try:
        _path().unlink()
    except OSError:
        pass


class SignedOut(Exception):
    pass


def request(method: str, path: str, body: dict | None = None, token: str | None = None) -> dict:
    """One call to the site as this computer. SignedOut when the site no longer knows its token."""
    base = site()
    if not safe_url(base):
        raise OSError("the site's address isn't safe to use")
    headers = {"User-Agent": "Ken", "Accept": "application/json"}  # a named client: Cloudflare refuses Python's default
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code == 401 and token:
            raise SignedOut() from None
        try:
            said = json.loads(e.read() or b"{}")
        except ValueError:
            said = {}
        raise SiteSaid(e.code, said if isinstance(said, dict) else {}) from None


class SiteSaid(Exception):
    def __init__(self, status: int, said: dict):
        super().__init__(str(said.get("error") or f"the site answered {status}"))
        self.status, self.said = status, said


def link() -> tuple[str, str] | None:
    """(the site, this computer's token) when they're signed in and apps are theirs to use here; else None."""
    if hosted():
        return None
    mine = load()
    return (mine["site"], mine["token"]) if mine.get("apps") == "ready" else None


def apply_env() -> bool:
    """Point Ken's apps tools at the site (or away from it) to match link(): the same settings a cloud Ken boots
    with, so everything downstream is the same code. True when it changed (open chats then reopen with their tools:
    engine._tools_stamp)."""
    if hosted():
        return False
    found = link()
    want = (f"{found[0]}/box/apps-mcp", found[1]) if found else ("", "")
    have = (os.environ.get("KEN_APPS_MCP_URL", ""), os.environ.get("KEN_APPS_MCP_TOKEN", ""))
    # Settings someone put there by hand (their own apps server) are left alone.
    if have == want or (not found and "/box/apps-mcp" not in have[0]):
        return False
    if found:
        os.environ["KEN_APPS_MCP_URL"], os.environ["KEN_APPS_MCP_TOKEN"] = want
    else:
        os.environ.pop("KEN_APPS_MCP_URL", None)
        os.environ.pop("KEN_APPS_MCP_TOKEN", None)
    return True


def _mac_name() -> str:
    name = ""
    try:
        import subprocess
        name = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=3).stdout.strip()
    except Exception:  # noqa: BLE001 - not a Mac, or it won't say
        name = ""
    return re.sub(r"[^A-Za-z0-9 ._-]", "", name or socket.gethostname().split(".")[0])[:60] or "this computer"


def start() -> dict:
    """Begin signing in: the page to open in their browser and the code both sides show."""
    global _signin
    verifier = secrets.token_urlsafe(32)
    challenge = hashlib.sha256(verifier.encode()).hexdigest()
    url = f"{site()}/mac/link?c={challenge}&name={urllib.parse.quote(_mac_name(), safe='')}"
    _signin = {"verifier": verifier, "url": url, "code": f"{challenge[:3]}-{challenge[3:6]}".upper(), "at": time.time()}
    return view()


def cancel() -> dict:
    global _signin
    _signin = None
    return view()


def check() -> dict:
    """While a sign-in waits: ask the site whether they've said yes. Signed in: ask their plan again (refresh)."""
    global _signin
    if _signin and time.time() - _signin["at"] > SIGNIN_FOR:
        _signin = None
    if not _signin:
        return refresh()
    try:
        got = request("POST", "/mac/token", {"verifier": _signin["verifier"]})
    except Exception:  # noqa: BLE001 - asked again in a moment
        return view()
    if got.get("token"):
        _save({"site": site(), "token": str(got["token"]), "checked": time.time(), **{k: got.get(k) for k in FACTS}})
        _signin = None
    return view()


def refresh() -> dict:
    """Ask the site who this is and where apps stand (their plan may have changed). A site that can't be reached
    changes nothing: what it said last stands."""
    mine = load()
    if mine:
        try:
            got = request("GET", "/mac/me", token=mine["token"])
            _save({**mine, "checked": time.time(), **{k: got.get(k) for k in FACTS}})
        except SignedOut:
            _forget()
        except Exception:  # noqa: BLE001
            pass
    return view()


def signout() -> dict:
    global _signin
    mine = load()
    if mine:
        try:
            request("POST", "/mac/signout", {}, token=mine["token"])
        except Exception:  # noqa: BLE001 - signed out here all the same
            pass
    _forget()
    _signin = None
    return view()


def view() -> dict:
    """For Settings → Apps: never the token."""
    mine = load()
    out: dict = {"signed_in": bool(mine), "site": site(), "pro_name": "Ken Pro", "pro_usd": 19}
    if mine:
        out.update({k: mine[k] for k in FACTS if mine.get(k) is not None})
    if _signin and not mine and time.time() - _signin["at"] <= SIGNIN_FOR:
        out["signing_in"] = {"url": _signin["url"], "code": _signin["code"]}
    return out


def apps(method: str, path: str = "", body: dict | None = None) -> dict:
    """The site's Apps routes for a signed-in computer (/mac/apps…): the list, Connect, Disconnect."""
    mine = load()
    if not mine:
        raise SignedOut()
    try:
        return request(method, "/mac/apps" + path, body, token=mine["token"])
    except SignedOut:
        _forget()
        raise


async def watch(changed) -> None:
    """While Ken runs: their plan is asked again now and then, so apps arrive when they upgrade and go when the plan
    does. `changed()` is told when the apps tools moved."""
    import asyncio
    while True:
        if not hosted() and load():
            await asyncio.to_thread(refresh)
            if apply_env():
                changed()
        await asyncio.sleep(CHECK_EVERY)
