"""The person's apps (Gmail, Slack, Notion and 1,700+ more), connected on their host's Apps page.

The host knows which apps are connected and makes one-tap Connect links; this computer only asks it, with the
same token it checks in with (KEN_KEEPALIVE_TOKEN), so no app or provider key is ever here. Ken runs
`ken --apps` (what's connected) and `ken --apps notion` (is Notion connected, and if not, the link to connect it).
On a host that runs the apps tools itself (KEN_APPS_MCP_URL is its /box/apps-mcp), `ken --apps-file <path> <TOOL>`
hands a file on this computer to a tool that takes one (a video to post, a picture, an attachment).

Ken on their own computer has the same apps once they sign in to their Ken account there (ken_account.py, with Ken
Pro): it then asks the site with its own token, and everything here is the same (host()).

More than one account of an app (two Gmails): the apps tools pick one per call with `account` on each
COMPOSIO_MULTI_EXECUTE_TOOL item, by the id the apps tools themselves list (COMPOSIO_MANAGE_CONNECTIONS). The host's
list has other ids and no names, so the accounts Ken and Settings see come from the apps tools, each named once with
the app's own profile call (GMAIL_GET_PROFILE with that account: its address) and kept in app-accounts.json; the host
adds when each was connected. An account that can't be named is "Account 2 · connected Nov 5".
"""
from __future__ import annotations

import datetime
import hashlib
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TIMEOUT = 15
MCP_TIMEOUT = 30
# The call that says whose account it is, for the apps where we know it. Others are named by alias or number.
PROFILE = {
    "gmail": ("GMAIL_GET_PROFILE", {}),
    "github": ("GITHUB_GET_THE_AUTHENTICATED_USER", {}),
    "notion": ("NOTION_GET_ABOUT_ME", {}),
    "googlecalendar": ("GOOGLECALENDAR_GET_CURRENT_USER", {}),  # email
    "instagram": ("INSTAGRAM_GET_USER_INFO", {}),  # username
    "youtube": ("YOUTUBE_LIST_CHANNELS", {"mine": True, "part": "snippet"}),  # customUrl, the @handle
    "linkedin": ("LINKEDIN_GET_MY_INFO", {}),  # localizedFirstName + localizedLastName
}
NAME_KEYS = ("emailAddress", "email", "user_email", "login", "username", "customUrl", "name")
RETRY_UNNAMED_S = 7 * 86400  # an account that couldn't be named is asked again after a week (each try is an app action)


def hosted() -> bool:
    return os.environ.get("KEN_KEEPALIVE_URL", "").startswith("https://") and bool(os.environ.get("KEN_KEEPALIVE_TOKEN"))


def host() -> tuple[str, str] | None:
    """Who Ken asks about apps, and the token it asks with: its host in the cloud, or, on their own computer, their
    Ken account once they've signed in and apps are theirs to use (ken_account.link). None: no apps here."""
    if hosted():
        return os.environ["KEN_KEEPALIVE_URL"].rsplit("/box/", 1)[0], os.environ["KEN_KEEPALIVE_TOKEN"]
    import ken_account
    return ken_account.link()


def on() -> bool:
    return host() is not None


def _url(app: str = "") -> str:
    return f"{host()[0]}/box/apps" + (f"?app={urllib.parse.quote(app)}" if app else "")


def _bearer() -> dict:
    # A named client: Cloudflare in front of the host refuses Python's default "Python-urllib" (403), as in voice.py.
    return {"Authorization": f"Bearer {host()[1]}", "User-Agent": "Ken"}


def use_apps_server(answer: dict) -> bool:
    """Where the host says this computer's apps are (its own Composio, or Agent37's), from its check-in answer or
    refresh_server(): a move between them takes without a restart. Running replies and jobs carry on with the server
    they started with; new ones (and idle chats, which reopen: engine._tools_stamp) use this one. The boot settings
    stay the fallback. True when it changed."""
    via = answer.get("apps_via") if isinstance(answer, dict) else None
    if via not in ("ken", "agent37") or os.environ.get("KEN_APPS", "1") != "1":
        return False  # a host that doesn't say, or apps turned off on this computer
    if via == "ken":
        server = answer.get("apps_mcp")
        url, token = (str(server.get("url", "")), str(server.get("token", ""))) if isinstance(server, dict) else ("", "")
    else:  # Agent37's own apps server, as ken-supervise picks it at boot
        url, token = os.environ.get("AGENT37_COMPOSIO_MCP_URL", ""), os.environ.get("AGENT37_MANAGED_TOKEN", "")
    if not url.startswith("https://") or not token:
        return False  # never leaves Ken with no apps server over a half answer
    if (os.environ.get("KEN_APPS_MCP_URL", ""), os.environ.get("KEN_APPS_MCP_TOKEN", "")) == (url, token):
        return False
    os.environ["KEN_APPS_MCP_URL"], os.environ["KEN_APPS_MCP_TOKEN"] = url, token
    return True


def refresh_server() -> bool:
    """Ask the host where the apps are now (its /box/apps-server), right after they move themselves in Settings → Apps."""
    req = urllib.request.Request(_url().replace("/box/apps", "/box/apps-server"), headers=_bearer())
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return use_apps_server(json.loads(r.read()))


def fetch(app: str = "") -> dict:
    """{"connected": [{"slug", "name", "accounts": [...]}], "apps_url": ..., "match": {...} | None}."""
    req = urllib.request.Request(_url(app), headers=_bearer())
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read())


# What's connected, said with every message (engine.state), so Ken never has to remember to check. Asked of the host at
# most once a minute, and again at once after they connect an app (forget_connected). If the host can't be asked, the
# last answer stands; with none, nothing is said rather than a guess.
CONNECTED_FOR = 60
_connected: tuple[float, str] | None = None


def connected_line(now: float | None = None, local: list[str] | None = None) -> str:
    """`local`: what this computer connects itself (Apple Calendar, an inbox over IMAP), read fresh each time."""
    global _connected
    now = time.time() if now is None else now
    if not (_connected and now - _connected[0] < CONNECTED_FOR):
        try:
            apps = fetch().get("connected") or []
            _connected = (now, [f"{a.get('name') or a.get('slug')}" + (f" ({len(a['accounts'])} accounts)" if len(a.get("accounts") or []) > 1 else "")
                                for a in apps])
        except Exception:  # noqa: BLE001 - the host asleep or busy: keep what it said last
            if not _connected:
                return ("apps connected right now: " + ", ".join(local)) if local else ""  # nothing known from the host
    names = [*_connected[1], *(local or [])]
    return ("apps connected right now: " + ", ".join(names)) if names else "no apps connected right now"


def forget_connected() -> None:
    global _connected
    _connected = None


# ------------------------------------------------------------------ the apps tools (MCP), for accounts

class McpError(Exception):
    pass


def safe_url(url: str) -> bool:
    import ken_account
    return ken_account.safe_url(url)


def mcp_ready() -> bool:
    return safe_url(os.environ.get("KEN_APPS_MCP_URL", "")) and bool(os.environ.get("KEN_APPS_MCP_TOKEN"))


def mcp_call(tool: str, arguments: dict):
    """One call to the apps MCP server (streamable HTTP, stateless): the tool's answer, parsed from JSON when it is."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}).encode()
    req = urllib.request.Request(os.environ["KEN_APPS_MCP_URL"], data=body, method="POST", headers={
        "Authorization": f"Bearer {os.environ['KEN_APPS_MCP_TOKEN']}", "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream", "User-Agent": "Ken"})
    with urllib.request.urlopen(req, timeout=MCP_TIMEOUT) as r:
        raw = r.read().decode("utf-8", "replace")
    # Either plain JSON or server-sent events, whose last `data:` line is the answer.
    events = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:")]
    reply = json.loads(events[-1] if events else raw)
    if "error" in reply:
        raise McpError(str(reply["error"].get("message") or reply["error"])[:300])
    result = reply.get("result") or {}
    text = "".join(c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text")
    if result.get("isError"):
        raise McpError(text[:300] or "the apps tool failed")
    try:
        return json.loads(text)
    except ValueError:
        return text


def _walk(obj):
    """Every dict inside a tool's answer (they nest it differently: data, results, response…)."""
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def mcp_accounts(slugs: list[str]) -> dict[str, list[dict]]:
    """{slug: [{"id", "alias", "default"}]} for the active accounts the apps tools have, in the order they list them."""
    answer = mcp_call("COMPOSIO_MANAGE_CONNECTIONS", {"toolkits": [{"name": s, "action": "list"} for s in slugs]})
    out: dict[str, list[dict]] = {}
    for d in _walk(answer):
        for slug in slugs:
            listed = d.get(slug)
            if slug in out or not isinstance(listed, dict) or not isinstance(listed.get("accounts"), list):
                continue
            out[slug] = [{"id": str(a["id"]), "alias": str(a.get("alias") or "").strip()[:80] or None, "default": bool(a.get("is_default"))}
                         for a in listed["accounts"]
                         if isinstance(a, dict) and a.get("id") and str(a.get("status", "active")).lower() == "active"]
    return out


def profile_name(slug: str, account: str) -> str | None:
    """Whose account it is (an address, a login), from the app's own profile call with that account."""
    if slug not in PROFILE:
        return None
    tool, arguments = PROFILE[slug]
    answer = mcp_call("COMPOSIO_MULTI_EXECUTE_TOOL", {
        "tools": [{"tool_slug": tool, "arguments": arguments, "account": account}],
        "thought": "Find out whose account this is, so Settings and Ken can tell their accounts apart."})
    for d in _walk(answer):  # LinkedIn: a person's name in two parts
        first, last = d.get("localizedFirstName"), d.get("localizedLastName")
        if isinstance(first, str) and first.strip():
            return f"{first.strip()} {last.strip() if isinstance(last, str) else ''}".strip()[:120]
    for key in NAME_KEYS:  # the most telling kind of name first, wherever the answer puts it
        for d in _walk(answer):
            v = d.get(key)
            if isinstance(v, str) and v.strip() and len(v) <= 120:
                return v.strip()
    return None


def _cache_path() -> Path:
    return Path(os.environ.get("KEN_HOME", str(Path.home() / ".ken"))) / "app-accounts.json"


def _cache() -> dict:
    try:
        return json.loads(_cache_path().read_text())
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict) -> None:
    try:
        path = _cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache))
        tmp.replace(path)
    except OSError:
        pass  # names are asked for again next time


def _when(ms) -> str:
    try:
        day = datetime.datetime.fromtimestamp(int(ms) / 1000)
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    return f"{day:%b} {day.day}" + ("" if day.year == datetime.date.today().year else f", {day.year}")


def with_accounts(connected: list[dict], now: float | None = None) -> list[dict]:
    """The host's connected apps, each with its accounts named: [{"id", "name", "label", "default", "connected_at",
    "via"}], oldest first. `via` is "apps" (the apps tools' id: what Ken passes as `account`, and how it's
    disconnected) or "host" (the apps tools couldn't be asked: the host's id, disconnected on the host)."""
    now = time.time() if now is None else now
    hosted_lists = {a["slug"]: list(reversed(a.get("account_list") or [])) for a in connected}  # the host lists newest first
    listed: dict[str, list[dict]] = {}
    if mcp_ready() and connected:
        try:
            listed = mcp_accounts([a["slug"] for a in connected])
        except Exception:  # noqa: BLE001 - the host's list still says what's connected
            listed = {}
    cache, changed = _cache(), False
    out = []
    for app in connected:
        slug, from_host = app["slug"], hosted_lists.get(app["slug"], [])
        mine = list(reversed(listed.get(slug, [])))  # oldest first, as the host's
        accounts = []
        if mine:
            # The two lists can only be lined up by order, so a date (or the host's name) is borrowed only when they agree in size.
            agree = len(mine) == len(from_host)
            for n, a in enumerate(mine):
                key = f"{slug}:{a['id']}"
                hit = cache.get(key)
                if a["alias"] is None and (hit is None or (hit.get("name") is None and now - hit.get("at", 0) > RETRY_UNNAMED_S)):
                    try:
                        name = profile_name(slug, a["id"])
                    except Exception:  # noqa: BLE001 - unnamed for now
                        name = None
                    hit = cache[key] = {"name": name, "at": now}
                    changed = True
                host = from_host[n] if agree else {}
                accounts.append({"id": a["id"], "name": a["alias"] or (hit or {}).get("name") or host.get("label"),
                                 "default": a["default"], "connected_at": host.get("connected_at"), "via": "apps"})
        else:
            accounts = [{"id": h["id"], "name": h.get("label"), "default": False, "connected_at": h.get("connected_at"), "via": "host"}
                        for h in from_host]
        for n, a in enumerate(accounts, 1):
            when = _when(a["connected_at"]) if a["connected_at"] else ""
            a["label"] = a["name"] or f"Account {n}" + (f" · connected {when}" if when else "")
        out.append({"slug": slug, "name": app.get("name") or slug, "accounts": accounts})
    if changed:
        _save_cache(cache)
    return out


def disconnect(slug: str, account: str) -> None:
    """Remove one account through the apps tools (the same list it was named from), and forget its name."""
    mcp_call("COMPOSIO_MANAGE_CONNECTIONS", {"toolkits": [{"name": slug, "action": "remove", "account_id": account}]})
    if any(a["id"] == account for a in mcp_accounts([slug]).get(slug, [])):
        raise McpError("the account is still connected")
    cache = _cache()
    if cache.pop(f"{slug}:{account}", None) is not None:
        _save_cache(cache)


def _app_line(a: dict) -> str:
    accounts = a.get("accounts") or []
    head = f"{a['name']} ({a['slug']})"
    if not accounts:
        return head
    if isinstance(accounts[0], str):  # an older host: names only
        return f"{head}: {', '.join(accounts)}"
    if len(accounts) == 1:
        return f"{head}: {accounts[0]['label']}"
    def one(x):
        return f"{x['label']} [account: {x['id']}{', the default' if x.get('default') else ''}]"
    return f"{head}: {len(accounts)} accounts: " + "; ".join(one(x) for x in accounts)


# Apps this computer connects itself, not through the apps tools: asked for by name, answered here (a name the apps
# catalog doesn't have, so `ken --apps "apple calendar"` would otherwise say there's no such app).
LOCAL_APPS = {"apple calendar": "Apple Calendar", "icloud calendar": "Apple Calendar", "apple": "Apple Calendar",
              "icloud": "Apple Calendar", "ical": "Apple Calendar", "calendar app": "Apple Calendar"}


def local_answer(app: str, home: Path | None = None, apps_url: str = "") -> str | None:
    if LOCAL_APPS.get(app.strip().lower()) != "Apple Calendar":
        return None
    home = home or Path(os.environ.get("KEN_HOME", str(Path.home() / ".ken")))
    try:
        cals = json.loads((home / "connections.json").read_text()).get("calendars", [])
    except (OSError, ValueError):
        cals = []
    if any(c.get("kind") == "apple" for c in cals):
        return "Apple Calendar is connected. Use calendar_events, calendar_add, calendar_change and calendar_delete."
    where = f" ({apps_url})" if apps_url else ""
    return ("Apple Calendar isn't connected. It connects in Settings → Apps → Apple Calendar" + where + ": they make an "
            "app-specific password for Ken in their Apple Account and paste it there with their Apple email. Tell them that "
            "in one or two lines; you'll see it connected in your next message.")


def describe(data: dict, app: str = "") -> str:
    """What `ken --apps` prints, for Ken to read."""
    connected = data.get("connected") or []
    lines = []
    if connected:
        lines.append("Connected apps: " + "; ".join(_app_line(a) for a in connected))
        if any(len(a.get("accounts") or []) > 1 and isinstance(a["accounts"][0], dict) for a in connected):
            lines.append("For an app with more than one account, pass `account` (the id in brackets) on every apps call "
                         "for it: the one they mean (\"my work Gmail\"); if it isn't clear which, ask them once.")
    else:
        lines.append("No apps are connected yet.")
    if app:
        match = data.get("match")
        if not match:
            lines.append(f'No app called "{app}" is available. Tell them, and offer the Apps page: '
                         f'{data.get("apps_url") or "Settings → Apps, in Ken on this computer"}')
        elif match.get("connected"):
            lines.append(f"{match['name']} is connected. Use the apps tools with it.")
        else:
            lines.append(f"{match['name']} isn't connected. Give them this one-tap link in one line, as is: "
                         f"{match['connect_url']}")
            lines.append("When they've connected it you'll be told; then carry on with what they asked.")
    lines.append(f"Every app: {data.get('apps_url') or 'Settings → Apps, in Ken on this computer'}")
    return "\n".join(lines)


# ------------------------------------------------------------------ files for the apps tools (Ken's own Composio)

def files_ready() -> bool:
    """The apps tools go through the host (its /box/apps-mcp), which can stage files for them."""
    return on() and "/box/apps-mcp" in os.environ.get("KEN_APPS_MCP_URL", "")


_FIELDS: dict[str, tuple[float, dict]] = {}


def file_fields(tool: str) -> dict:
    """Which of a tool's inputs take a file and which take a link, from its schema, as the host reads it
    (/box/apps-fields): {"files": ["video_file", "child_video_files[]"…], "links": ["video_url"…]}. Kept for an hour
    per tool; raises when the host can't say (then nothing is handed over)."""
    tool = tool.upper()
    hit = _FIELDS.get(tool)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    req = urllib.request.Request(_url().replace("/box/apps", "/box/apps-fields") + "?tool=" + urllib.parse.quote(tool), headers=_bearer())
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        got = json.loads(r.read())
    fields = {"files": list(got.get("files") or []), "links": list(got.get("links") or [])}
    _FIELDS[tool] = (time.time(), fields)
    return fields


def stage_file(path: str, tool: str, app: str = "") -> dict:
    """Put a file on this computer where the apps tools can read it: the host asks Composio for an upload address,
    the file goes straight there, and what comes back ({"name", "mimetype", "s3key"}) is the tool's file argument."""
    file = Path(path).expanduser()
    size = file.stat().st_size
    mimetype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
    md5 = hashlib.md5()
    with file.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            md5.update(chunk)
    body = json.dumps({"tool": tool.upper(), "app": app or tool.split("_", 1)[0].lower(), "name": file.name,
                       "mimetype": mimetype, "md5": md5.hexdigest(), "size": size}).encode()
    req = urllib.request.Request(_url().replace("/box/apps", "/box/apps-file"), data=body, method="POST",
                                 headers={**_bearer(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            staged = json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            raise McpError(json.loads(e.read()).get("error") or "the host refused") from None
        except ValueError:
            raise McpError("the host refused") from None
    with file.open("rb") as f:  # straight to Composio's storage, not through the host
        put = urllib.request.Request(staged["upload_url"], data=f, method="PUT",
                                     headers={**(staged.get("upload_headers") or {}), "Content-Length": str(size), "User-Agent": "Ken"})
        with urllib.request.urlopen(put, timeout=600) as r:
            r.read()
    return staged["file"]


def file_main(argv: list[str]) -> int:
    """`ken --apps-file <path> <TOOL_SLUG>`: prints the file argument to pass to that apps tool."""
    if len(argv) < 2:
        print("Usage: --apps-file <path to the file> <the apps tool's slug, e.g. YOUTUBE_UPLOAD_VIDEO>")
        return 1
    if not files_ready():
        print("Files can't be handed to the apps tools on this computer yet. Tell them plainly that the post or "
              "email can't carry this file for now.")
        return 1
    try:
        staged = stage_file(argv[0], argv[1], argv[2] if len(argv) > 2 else "")
    except FileNotFoundError:
        print(f"There's no file at {argv[0]}.")
        return 1
    except Exception as e:  # noqa: BLE001 - say it plainly; Ken tells them
        print(f"Couldn't hand the file to the apps tools just now ({str(e)[:200]}). Try once more; if it still fails, tell them plainly.")
        return 1
    print(json.dumps(staged))
    print(f"Pass that, exactly as printed, as the file argument of {argv[1].upper()} (the one its schema says takes a file).")
    return 0


# On their own computer with no Ken account signed in (or not on Ken Pro): what Ken says, once asked.
NOT_ON = ("Apps (Gmail, Google Calendar, Instagram, Notion and 1,700+ more) aren't set up on this computer. They turn on "
          "in Settings → Apps: sign in to their Ken account there; apps come with Ken Pro. Tell them that in one line, "
          "and carry on with what you can do without the app.")


def _watch_for(slug: str, name: str) -> None:
    """Ask this computer's own Ken to notice when they've connected the app from the link (web.py apps_watch)."""
    try:
        home = Path(os.environ.get("KEN_HOME", str(Path.home() / ".ken")))
        token = (home / "web-token").read_text().strip()
        body = json.dumps({"slug": slug, "name": name}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{os.environ.get('KEN_WEB_PORT', '7777')}/api/account/apps/watch", data=body,
                                     method="POST", headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            r.read()
    except Exception:  # noqa: BLE001 - Ken still sees it connected in its next message's note
        pass


def main(argv: list[str]) -> int:
    app = " ".join(argv).strip()
    if app and LOCAL_APPS.get(app.lower()):  # connected on this computer, not through the apps tools
        try:
            url = fetch().get("apps_url", "") if on() else ""
        except Exception:  # noqa: BLE001 - the answer stands without the link
            url = ""
        print(local_answer(app, apps_url=url))
        return 0
    if not on():
        print(NOT_ON)
        return 1
    try:
        data = fetch(app)
        if data.get("connected"):
            data["connected"] = with_accounts(data["connected"])
        print(describe(data, app))
        match = data.get("match") or {}
        if app and match.get("slug") and not match.get("connected") and not hosted():
            _watch_for(match["slug"], match.get("name") or match["slug"])  # nobody tells this computer: it looks
        return 0
    except Exception:  # noqa: BLE001 - say it plainly; Ken tells them
        print("Couldn't check their apps just now. Try once more in a minute; if it still fails, tell them plainly.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
