"""Ken on their own computer, signed in to their Ken account (ken_account.py): signing in through the browser, apps
only when the account is on Ken Pro, the same apps code as Ken in the cloud pointed at the site with this computer's
own token, and Settings → Apps' routes. The site here is a stand-in that answers like ken-hosted's /mac/… routes."""
import asyncio
import hashlib
import io
import json
import os
import stat
import sys
import tempfile
import urllib.error
from pathlib import Path

import pytest

os.environ["KEN_HOME"] = tempfile.mkdtemp()  # never a live Ken (see conftest.py)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import apps  # noqa: E402
import ken_account  # noqa: E402
import web  # noqa: E402
from test_hosted import engine, signed_in  # noqa: E402,F401

SITE = "https://kencomputer.dev"
TOKEN = "mac_" + "a" * 64
WHO = {"email": "sam@example.com", "name": "Sam", "plan": "Ken Pro", "pro": True, "apps": "ready", "pro_name": "Ken Pro",
       "pro_usd": 19, "upgrade_url": f"{SITE}/account/plans", "site": SITE}


class Site:
    """The site's side: who has said yes, who the token is, what's connected."""

    def __init__(self):
        self.approved, self.who, self.signed_out, self.down = set(), dict(WHO), False, False
        self.connected = [{"slug": "gmail", "name": "Gmail", "accounts": ["sam@example.com"], "account_list": [{"id": "ca_1", "connected_at": 1, "label": None}]}]
        self.calls = []

    def urlopen(self, req, timeout=None):
        url, method = req.full_url, req.get_method()
        body = json.loads(req.data) if req.data else None
        auth = req.headers.get("Authorization", "")
        self.calls.append((method, url.replace(SITE, ""), auth, body))
        if self.down:
            raise urllib.error.URLError("offline")
        path = url.replace(SITE, "")

        def refuse(status, said):
            raise urllib.error.HTTPError(url, status, "no", {}, io.BytesIO(json.dumps(said).encode()))
        if path == "/mac/token":
            challenge = hashlib.sha256(body["verifier"].encode()).hexdigest()
            return io.BytesIO(json.dumps({"token": TOKEN, **self.who} if challenge in self.approved else {"pending": True}).encode())
        if path.startswith("/app-logos/"):
            r = io.BytesIO(b"<svg/>")
            r.headers = {"Content-Type": "image/svg+xml"}
            return r
        if auth != f"Bearer {TOKEN}" or self.signed_out:
            refuse(401, {"error": "signed_out"})
        if path == "/mac/me":
            return io.BytesIO(json.dumps(self.who).encode())
        if path == "/mac/signout":
            self.signed_out = True
            return io.BytesIO(b'{"ok": true}')
        if self.who["apps"] != "ready":
            refuse(402, {"error": "Apps on your Mac come with Ken Pro.", "apps": self.who["apps"]})
        if path.startswith("/mac/apps/connect"):
            return io.BytesIO(json.dumps({"url": f"https://connect.composio.dev/link/{body['app']}"}).encode())
        if path.startswith("/mac/apps/disconnect"):
            self.connected = [a for a in self.connected if a["account_list"][0]["id"] != body["id"]]
            return io.BytesIO(b'{"ok": true}')
        if path.startswith("/mac/apps"):
            return io.BytesIO(json.dumps({"connected": [{**a, "logo": f"{SITE}/app-logos/{a['slug']}"} for a in self.connected],
                                          "apps": [{"slug": "notion", "name": "Notion", "logo": f"{SITE}/app-logos/notion", "connected": False}]}).encode())
        if path.startswith("/box/apps"):
            return io.BytesIO(json.dumps({"connected": self.connected, "apps_url": "", "match": None}).encode())
        refuse(404, {"error": "not_found"})


@pytest.fixture
def site(monkeypatch, tmp_path):
    for k in ("KEN_KEEPALIVE_URL", "KEN_KEEPALIVE_TOKEN", "KEN_PLATFORM", "KEN_APPS_MCP_URL", "KEN_APPS_MCP_TOKEN", "KEN_SITE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("KEN_HOME", str(tmp_path))
    monkeypatch.setattr(ken_account, "_signin", None)
    monkeypatch.setattr(ken_account, "_mac_name", lambda: "Sam's Mac".replace("'", ""))
    s = Site()
    monkeypatch.setattr(ken_account.urllib.request, "urlopen", s.urlopen)
    monkeypatch.setattr(apps.urllib.request, "urlopen", s.urlopen)
    web._APPS_KEPT.clear()
    apps.forget_connected()
    yield s
    web._APPS_KEPT.clear()
    apps.forget_connected()


def sign_in(site):
    view = ken_account.start()
    site.approved.add(view["signing_in"]["url"].split("c=")[1].split("&")[0])
    return ken_account.check()


def test_signing_in_opens_the_site_with_a_hash_and_picks_the_token_up_after_their_yes(site, tmp_path):
    view = ken_account.start()
    url, code = view["signing_in"]["url"], view["signing_in"]["code"]
    challenge = url.split("c=")[1].split("&")[0]
    assert url == f"{SITE}/mac/link?c={challenge}&name=Sams%20Mac" and len(challenge) == 64
    assert code == f"{challenge[:3]}-{challenge[3:6]}".upper()
    assert ken_account.check()["signed_in"] is False  # they haven't said yes
    verifier = site.calls[-1][3]["verifier"]
    assert hashlib.sha256(verifier.encode()).hexdigest() == challenge and verifier not in url  # only this computer has the secret
    site.approved.add(challenge)
    view = ken_account.check()
    assert view["signed_in"] and view["email"] == "sam@example.com" and view["apps"] == "ready" and "signing_in" not in view
    assert "token" not in view and TOKEN not in json.dumps(view)
    saved = tmp_path / "account.json"
    assert json.loads(saved.read_text())["token"] == TOKEN
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600


def test_apps_are_on_only_for_an_account_with_apps_ready(site, monkeypatch):
    assert ken_account.link() is None and not apps.on()
    sign_in(site)
    assert ken_account.link() == (SITE, TOKEN) and apps.on() and not apps.hosted()
    site.who.update(pro=False, apps="upgrade", plan="Ken Plus")
    assert ken_account.refresh()["apps"] == "upgrade"
    assert ken_account.link() is None and not apps.on()


def test_the_apps_tools_point_at_the_site_with_this_computers_token_and_follow_the_plan(site):
    sign_in(site)
    assert ken_account.apply_env() is True
    assert (os.environ["KEN_APPS_MCP_URL"], os.environ["KEN_APPS_MCP_TOKEN"]) == (f"{SITE}/box/apps-mcp", TOKEN)
    assert apps.mcp_ready() and apps.files_ready()
    assert ken_account.apply_env() is False  # nothing changed
    site.who.update(pro=False, apps="upgrade")
    ken_account.refresh()
    assert ken_account.apply_env() is True
    assert "KEN_APPS_MCP_URL" not in os.environ and "KEN_APPS_MCP_TOKEN" not in os.environ


def test_an_apps_server_someone_set_by_hand_is_left_alone(site, monkeypatch):
    monkeypatch.setenv("KEN_APPS_MCP_URL", "https://apps.example/mcp")
    monkeypatch.setenv("KEN_APPS_MCP_TOKEN", "theirs")
    assert ken_account.apply_env() is False
    assert os.environ["KEN_APPS_MCP_URL"] == "https://apps.example/mcp"


def test_ken_in_the_cloud_never_uses_an_account_file(site, monkeypatch):
    sign_in(site)
    monkeypatch.setenv("KEN_KEEPALIVE_URL", "https://host.example/box/checkin")
    monkeypatch.setenv("KEN_KEEPALIVE_TOKEN", "checkin-tok")
    assert ken_account.link() is None and ken_account.apply_env() is False
    assert apps.host() == ("https://host.example", "checkin-tok")


def test_a_site_that_cant_be_reached_changes_nothing_and_a_token_it_no_longer_knows_signs_out(site):
    sign_in(site)
    site.down = True
    assert ken_account.refresh()["apps"] == "ready" and ken_account.link()
    site.down, site.signed_out = False, True
    assert ken_account.refresh() == {"signed_in": False, "site": SITE, "pro_name": "Ken Pro", "pro_usd": 19}
    assert ken_account.link() is None


def test_signing_out_tells_the_site_and_forgets_the_token(site, tmp_path):
    sign_in(site)
    assert ken_account.signout()["signed_in"] is False
    assert site.signed_out and not (tmp_path / "account.json").exists()


def test_a_sign_in_for_another_site_isnt_used(site, monkeypatch):
    sign_in(site)
    monkeypatch.setenv("KEN_SITE", "https://other.example")
    assert ken_account.load() == {} and ken_account.link() is None


def test_only_https_or_this_computer_itself():
    assert ken_account.safe_url("https://kencomputer.dev/box/apps-mcp")
    assert ken_account.safe_url("http://127.0.0.1:8799/box/apps-mcp") and ken_account.safe_url("http://localhost:8799")
    assert not ken_account.safe_url("http://kencomputer.dev") and not ken_account.safe_url("http://127.0.0.1.evil.example/")


def test_ken_asks_the_site_whats_connected_as_this_computer(site, capsys):
    assert apps.main([]) == 1
    assert "Settings → Apps" in capsys.readouterr().out and "Ken Pro" in apps.NOT_ON
    sign_in(site)
    assert apps.main([]) == 0
    out = capsys.readouterr().out
    assert "Connected apps: Gmail (gmail)" in out and "Every app: Settings → Apps, in Ken on this computer" in out
    assert ("GET", "/box/apps", f"Bearer {TOKEN}", None) in site.calls


async def test_settings_signs_in_and_never_shows_the_token(engine, aiohttp_client, site):  # noqa: F811
    app, client = await signed_in(engine, aiohttp_client)
    assert await (await client.get("/api/account")).json() == {"signed_in": False, "site": SITE, "pro_name": "Ken Pro", "pro_usd": 19, "watching": []}
    started = await (await client.post("/api/account", json={"action": "signin"})).json()
    assert started["signing_in"]["url"].startswith(f"{SITE}/mac/link?c=")
    assert "signing_in" in await (await client.post("/api/account", json={"action": "check"})).json()
    site.approved.add(started["signing_in"]["url"].split("c=")[1].split("&")[0])
    done = await client.post("/api/account", json={"action": "check"})
    assert TOKEN not in await done.text()
    assert (await done.json())["apps"] == "ready"
    assert os.environ["KEN_APPS_MCP_URL"] == f"{SITE}/box/apps-mcp"  # Ken's apps tools are on from this moment
    assert (await (await client.post("/api/account", json={"action": "signout"})).json())["signed_in"] is False
    assert "KEN_APPS_MCP_URL" not in os.environ
    assert (await client.post("/api/account", json={"action": "nonsense"})).status == 400


async def test_settings_lists_connects_and_disconnects_through_this_computer(engine, aiohttp_client, site, monkeypatch):  # noqa: F811
    app, client = await signed_in(engine, aiohttp_client)
    assert (await client.get("/api/account/apps")).status == 401  # nobody signed in
    sign_in(site)
    app._account_changed()
    data = await (await client.get("/api/account/apps?q=not")).json()
    assert [a["logo"] for a in data["apps"]] == ["/app-logos/notion"] and data["connected"][0]["logo"] == "/app-logos/gmail"
    assert ("GET", "/mac/apps?q=not", f"Bearer {TOKEN}", None) in site.calls
    monkeypatch.setattr(app, "_watch_app", lambda slug, name: site.calls.append(("watch", slug, name, None)))
    assert await (await client.post("/api/account/apps/connect", json={"app": "notion", "name": "Notion"})).json() == {"url": "https://connect.composio.dev/link/notion"}
    assert ("watch", "notion", "Notion", None) in site.calls
    assert (await client.post("/api/account/apps/connect", json={"app": "../x"})).status == 400
    assert (await client.post("/api/account/apps/disconnect", json={"id": "ca_1"})).status == 200
    assert site.connected == []
    # Ken's own list of named accounts (the same route as Ken in the cloud) works on this computer too.
    assert (await client.get("/api/apps")).status == 200


async def test_a_plan_that_stopped_shows_the_upgrade_again(engine, aiohttp_client, site):  # noqa: F811
    app, client = await signed_in(engine, aiohttp_client)
    sign_in(site)
    app._account_changed()
    site.who.update(pro=False, apps="upgrade")
    r = await client.get("/api/account/apps")
    assert r.status == 402 and (await r.json())["apps"] == "upgrade"
    assert (await (await client.get("/api/account")).json())["apps"] == "upgrade"
    assert "KEN_APPS_MCP_URL" not in os.environ and (await client.get("/api/apps")).status == 404


async def test_ken_hears_when_an_app_they_went_to_connect_is_connected(engine, aiohttp_client, site, monkeypatch):  # noqa: F811
    app, client = await signed_in(engine, aiohttp_client)
    sign_in(site)
    app._account_changed()
    monkeypatch.setattr(web, "WATCH_APP_EVERY_S", 0.01)
    heard = []

    async def app_connected(slug, name):
        heard.append((slug, name))
    monkeypatch.setattr(engine, "app_connected", app_connected)
    assert (await client.post("/api/account/apps/watch", json={"slug": "notion", "name": "Notion"})).status == 200
    assert (await client.post("/api/account/apps/watch", json={"slug": "notion", "name": "Notion"})).status == 200  # one watch per app
    await asyncio.sleep(0.05)
    assert heard == [] and (await (await client.get("/api/account")).json())["watching"] == ["notion"]
    site.connected.append({"slug": "notion", "name": "Notion", "accounts": [], "account_list": [{"id": "ca_2", "connected_at": 2, "label": None}]})
    for _ in range(100):
        await asyncio.sleep(0.02)
        if heard:
            break
    assert heard == [("notion", "Notion")] and not app._app_watches


async def test_logos_come_through_this_computer_and_are_kept(engine, aiohttp_client, site):  # noqa: F811
    app, client = await signed_in(engine, aiohttp_client)
    r = await client.get("/app-logos/gmail")
    assert r.status == 200 and r.headers["Content-Type"] == "image/svg+xml" and "sandbox" in r.headers["Content-Security-Policy"]
    asked = len(site.calls)
    assert (await client.get("/app-logos/gmail")).status == 200 and len(site.calls) == asked  # from disk
    assert (await client.get("/app-logos/..%2Fx")).status == 404


async def test_ken_in_the_cloud_has_no_account_routes(engine, aiohttp_client, site, monkeypatch):  # noqa: F811
    app, client = await signed_in(engine, aiohttp_client)
    monkeypatch.setenv("KEN_PLATFORM", "test-cloud")
    assert (await client.get("/api/account")).status == 404
    assert (await client.get("/api/account/apps")).status == 404
    assert (await client.get("/app-logos/gmail")).status == 404
