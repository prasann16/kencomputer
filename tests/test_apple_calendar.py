"""Apple Calendar over CalDAV with an app-specific password, against a stand-in for Apple's server: it says where the
account's calendars live (a per-account address), refuses a wrong password, keeps a reminders list beside the
calendars, and refuses a change made against an older version of an event (changed on their phone meanwhile)."""
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import apps  # noqa: E402
import connections  # noqa: E402
from connections import AppleCalendar, Connections  # noqa: E402

APPLE_ID, PASSWORD = "sara@example.com", "abcd-efgh-ijkl-mnop"
HOME = "https://p52-caldav.icloud.com/123/calendars/"
CAL = HOME + "home/"


def multistatus(*responses: str) -> str:
    return ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            + "".join(responses) + "</d:multistatus>")


def ics(uid: str, title: str, start: datetime, end: datetime) -> str:
    f = "%Y%m%dT%H%M%SZ"
    return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Apple//EN\r\nBEGIN:VEVENT\r\n"
            f"UID:{uid}\r\nDTSTAMP:20261201T000000Z\r\nDTSTART:{start.strftime(f)}\r\nDTEND:{end.strftime(f)}\r\n"
            f"SUMMARY:{title}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


class Apple:
    """Just enough of caldav.icloud.com."""

    def __init__(self):
        self.events: dict[str, tuple[str, str]] = {}  # url -> (etag, ics)
        self.version = 0
        self.asked: list[tuple[str, str]] = []

    def put(self, url: str, body: str) -> str:
        self.version += 1
        self.events[url] = (f'"v{self.version}"', body)
        return self.events[url][0]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url, method = str(request.url), request.method
        self.asked.append((method, url))
        if request.headers.get("authorization") != httpx.BasicAuth(APPLE_ID, PASSWORD)._auth_header:
            return httpx.Response(401)
        if method == "PROPFIND" and url == "https://caldav.icloud.com/":
            return httpx.Response(207, text=multistatus(
                "<d:response><d:href>/</d:href><d:propstat><d:prop><d:current-user-principal><d:href>/123/principal/"
                "</d:href></d:current-user-principal></d:prop></d:propstat></d:response>"))
        if method == "PROPFIND" and url == "https://caldav.icloud.com/123/principal/":
            return httpx.Response(207, text=multistatus(
                f"<d:response><d:href>/123/principal/</d:href><d:propstat><d:prop><c:calendar-home-set><d:href>{HOME}"
                "</d:href></c:calendar-home-set></d:prop></d:propstat></d:response>"))
        if method == "PROPFIND" and url == HOME:
            def one(href, name, kind, comps):
                comp = "".join(f'<c:comp name="{c}"/>' for c in comps)
                return (f"<d:response><d:href>{href}</d:href><d:propstat><d:prop><d:displayname>{name}</d:displayname>"
                        f"<d:resourcetype><d:collection/>{kind}</d:resourcetype><c:supported-calendar-component-set>{comp}"
                        "</c:supported-calendar-component-set></d:prop></d:propstat></d:response>")
            return httpx.Response(207, text=multistatus(
                one("/123/calendars/", "", "", []), one("/123/calendars/home/", "Home", "<c:calendar/>", ["VEVENT"]),
                one("/123/calendars/tasks/", "Reminders", "<c:calendar/>", ["VTODO"])))
        if method == "REPORT" and url == CAL:
            return httpx.Response(207, text=multistatus(*(
                f"<d:response><d:href>{httpx.URL(u).path}</d:href><d:propstat><d:prop><d:getetag>{etag}</d:getetag>"
                f"<c:calendar-data>{body.replace('&', '&amp;').replace('<', '&lt;')}</c:calendar-data></d:prop></d:propstat></d:response>"
                for u, (etag, body) in self.events.items())))
        if method == "PUT" and url.startswith(CAL):
            have = self.events.get(url)
            if request.headers.get("if-none-match") == "*" and have:
                return httpx.Response(412)
            if request.headers.get("if-match") and (not have or have[0] != request.headers["if-match"]):
                return httpx.Response(412)
            return httpx.Response(201, headers={"etag": self.put(url, request.content.decode())})
        if method == "GET" and url in self.events:
            etag, body = self.events[url]
            return httpx.Response(200, text=body, headers={"etag": etag})
        if method == "DELETE" and url in self.events:
            if request.headers.get("if-match") and self.events[url][0] != request.headers["if-match"]:
                return httpx.Response(412)
            del self.events[url]
            return httpx.Response(204)
        return httpx.Response(404)


@pytest.fixture
def apple(monkeypatch):
    server = Apple()
    client = httpx.Client(transport=httpx.MockTransport(server))
    monkeypatch.setattr(httpx, "request", lambda method, url, **kw: client.request(method, url, **{k: v for k, v in kw.items() if k != "timeout"}))
    return server


async def tool_names(conns) -> set[str]:
    """The tools as the ChatGPT side gets them (its own tools server over stdio, built from the same code as Claude's)."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    spec = conns.mcp(backend="codex")["ken"]
    async with stdio_client(StdioServerParameters(command=spec["command"], args=spec["args"])) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return {t.name for t in (await session.list_tools()).tools}


@pytest.fixture
def conns(tmp_path, monkeypatch):
    monkeypatch.setattr(connections.crash, "track", lambda *a, **k: None)
    return Connections(tmp_path)


async def test_connecting_finds_the_calendars_and_never_shows_the_password(apple, conns, tmp_path):
    status = await conns.connect_apple_calendar(" Sara@Example.com ".lower(), PASSWORD)
    assert status["apple_calendar"]["connected"] and status["calendars"] == [{"name": "Apple Calendar", "kind": "apple"}]
    assert PASSWORD not in json.dumps(status)
    kept = json.loads((tmp_path / "connections.json").read_text())["calendars"][0]
    assert kept["home"] == HOME and kept["password"] == PASSWORD  # the dashes kept
    if sys.platform != "win32":  # Windows has no owner-only file modes
        assert oct((tmp_path / "connections.json").stat().st_mode)[-3:] == "600"


async def test_a_wrong_password_is_said_plainly(apple, conns):
    with pytest.raises(ValueError, match="app-specific one you made for Ken"):
        await conns.connect_apple_calendar(APPLE_ID, "not-the-password")
    assert not conns.status()["apple_calendar"]["connected"]


def test_reminder_lists_arent_calendars(apple):
    account = AppleCalendar({"apple_id": APPLE_ID, "password": PASSWORD, "home": HOME})
    assert account.calendars() == [{"name": "Home", "url": CAL}]


async def test_add_read_move_and_delete(apple, conns):
    await conns.connect_apple_calendar(APPLE_ID, PASSWORD)
    tomorrow = date.today() + timedelta(days=1)
    cals = connections.Calendars(conns.load()["calendars"])
    added = cals.apple_account().add("Dentist", f"{tomorrow} 15:00", location="Rua Augusta")
    assert added.startswith("Added to Home: Dentist") and "15:00–16:00" in added
    listed = cals.events(str(tomorrow))
    assert "15:00–16:00 · Dentist · Rua Augusta [Home] [id: " in listed
    event_id = listed.split("[id: ")[1].rstrip("]")
    assert cals.apple_account().change(event_id, start=f"{tomorrow} 17:30") == "Changed: Dentist."
    assert "17:30–18:30 · Dentist" in cals.events(str(tomorrow))  # moved, same length
    # Changed on their phone meanwhile: Ken's change is refused, never written over theirs.
    etag, body = apple.events[event_id]
    apple.put(event_id, body.replace("Dentist", "Dentist (moved by me)"))
    real_get = AppleCalendar._get
    stale = lambda self, href: (real_get(self, href)[0], etag)  # Ken read it before the phone changed it
    AppleCalendar._get = stale
    try:
        with pytest.raises(connections.AppleCalendarError, match="just changed on their phone"):
            cals.apple_account().change(event_id, title="Dentist!")
    finally:
        AppleCalendar._get = real_get
    assert cals.apple_account().delete(event_id) == "Deleted: Dentist (moved by me)."
    assert "Nothing on the calendar" in cals.events(str(tomorrow))


async def test_ken_gets_the_tools_and_knows_what_it_may_change(apple, conns):
    data = conns.load()
    data["calendars"] = [{"name": "Work", "url": "https://example.com/work.ics"}]
    conns.save(data)
    await conns.connect_apple_calendar(APPLE_ID, PASSWORD)
    prompt = conns.prompt()
    assert "APPLE CALENDAR (sara@example.com) is connected" in prompt and "wait for a yes" in prompt
    assert "CALENDAR (Work): `calendar_events` reads these too, read-only" in prompt
    assert conns.mcp()["ken"]["name"] == "ken"  # Claude's, in this process
    if sys.platform == "win32":  # the tools servers it starts linger on Windows and slow the timed tests after it
        return
    assert {"calendar_events", "calendar_add", "calendar_change", "calendar_delete"} <= await tool_names(conns)
    # Removing it (like any calendar) takes the change tools away again.
    await conns.remove_calendar(1)
    assert "calendar_add" not in await tool_names(conns) and "calendar_events" in await tool_names(conns)


def test_ken_apps_answers_for_apple_calendar(tmp_path):
    assert "isn't connected" in apps.local_answer("Apple Calendar", tmp_path, "https://kencomputer.dev/app#settings/apps")
    (tmp_path / "connections.json").write_text(json.dumps({"calendars": [{"kind": "apple", "apple_id": APPLE_ID}]}))
    assert apps.local_answer("icloud", tmp_path).startswith("Apple Calendar is connected")
    assert apps.local_answer("gmail", tmp_path) is None  # the apps tools answer for the rest


def test_the_connected_note_lists_what_this_computer_connects(monkeypatch):
    apps.forget_connected()
    monkeypatch.setattr(apps, "fetch", lambda app="": {"connected": []})
    assert apps.connected_line(1000, local=["Apple Calendar"]) == "apps connected right now: Apple Calendar"
    assert apps.connected_line(1001) == "no apps connected right now"
    apps.forget_connected()

    def down(app=""):
        raise OSError("asleep")
    monkeypatch.setattr(apps, "fetch", down)
    assert apps.connected_line(2000, local=["IMAP inbox (a@b.com)"]) == "apps connected right now: IMAP inbox (a@b.com)"
    assert apps.connected_line(2001) == ""
