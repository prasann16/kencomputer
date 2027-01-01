"""The phone door (phone_door.py): the Ken phone app reaching this computer's Ken. What it must never let through."""
import asyncio
import json
import os
import socket
import stat
import time

import aiohttp
import pytest
from aiohttp import web

import phone_door
from phone_door import PhoneDoor

NAME = "my-mac.tail1234.ts.net"
OWNER = "me@example.com"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Rig:
    """A door in front of a stand-in Ken that records what reaches it, with a stand-in for Tailscale's command."""

    def __init__(self, tmp_path, monkeypatch):
        self.home = tmp_path / "home"
        self.home.mkdir()
        (self.home / "web-token").write_text("kens-own-token\n")
        self.ts = tmp_path / "ts"
        self.ts.mkdir()
        self.serve({})
        self.status({"BackendState": "Running", "Self": {"DNSName": NAME + ".", "UserID": 7}, "User": {"7": {"LoginName": OWNER}}})
        cli = tmp_path / "tailscale"
        cli.write_text(f"""#!/bin/sh
echo "$@" >> "{self.ts}/calls"
case "$1 $2" in
  "status --json") cat "{self.ts}/status";;
  "serve status") cat "{self.ts}/serve";;
  *) [ -f "{self.ts}/serve-fails" ] && exit 1;;
esac
exit 0
""")
        cli.chmod(0o755)
        monkeypatch.setenv("KEN_TAILSCALE", str(cli))
        self.seen: list[dict] = []
        self.told: list[str] = []
        self.sockets: list = []
        self.engine_port, self.port = free_port(), free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.door: PhoneDoor | None = None
        self.token = ""

    def serve(self, data):
        (self.ts / "serve").write_text(json.dumps(data))

    def status(self, data):
        (self.ts / "status").write_text(json.dumps(data))

    def calls(self) -> str:
        return (self.ts / "calls").read_text() if (self.ts / "calls").exists() else ""

    async def _engine(self, request: web.Request):
        body = await request.read()
        self.seen.append({"method": request.method, "path": request.path, "query": dict(request.query),
                          "headers": {k.lower(): v for k, v in request.headers.items()}, "body": body})
        if request.headers.get("Upgrade", "").lower() == "websocket":
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            self.sockets.append(ws)
            await ws.send_json({"type": "hello", "rev": "test"})
            async for _ in ws:
                pass
            return ws
        if request.path.endswith("/files/clip.mp4"):
            data = bytes(range(256)) * 40
            if rng := request.headers.get("Range"):
                a, b = rng.removeprefix("bytes=").split("-")
                return web.Response(status=206, body=data[int(a):int(b) + 1], content_type="video/mp4",
                                    headers={"Content-Range": f"bytes {a}-{b}/{len(data)}", "Accept-Ranges": "bytes"})
            return web.Response(body=data, content_type="video/mp4")
        return web.json_response({"ok": True, "got": len(body)}, headers={"Set-Cookie": "ken_token=kens-own-token"})

    async def start(self, on=True):
        app = web.Application(client_max_size=1024 ** 3)
        app.router.add_route("*", "/{rest:.*}", self._engine)
        self.engine = web.AppRunner(app)
        await self.engine.setup()
        await web.TCPSite(self.engine, "127.0.0.1", self.engine_port).start()

        async def notify(text):
            self.told.append(text)

        self.door = PhoneDoor(self.home, self.engine_port, notify=notify, port=self.port)
        self.http = aiohttp.ClientSession()
        if on:
            await self.door.switch(True)
            assert self.door.runner is not None, self.door.problem
        return self

    async def stop(self):
        await self.http.close()
        await self.door.stop()
        await self.engine.cleanup()

    async def pair(self, name="Test iPhone") -> str:
        code = self.door.pair()["pairing"]["code"]
        async with self.http.post(self.base + "/app/pair", json={"code": code, "name": name}) as r:
            assert r.status == 200, await r.text()
            self.token = (await r.json())["token"]
        return self.token

    def auth(self, token=None):
        return {"Authorization": f"Bearer {token or self.token}"}

    def log(self) -> str:
        f = self.home / "logs" / "phone-door.log"
        return f.read_text() if f.exists() else ""


@pytest.fixture
async def rig(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    yield r
    if r.door is not None:
        await r.stop()


# ---------------------------------------------------------------------- off, on, Tailscale

async def test_door_off_by_default(rig):
    await rig.start(on=False)
    await rig.door.start() if rig.door.on() else None
    assert not rig.door.on() and rig.door.runner is None
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", rig.port), timeout=1).close()
    assert rig.door.view()["on"] is False


async def test_on_listens_on_this_computer_only_and_shares_through_tailscale(rig):
    await rig.start()
    host = rig.door.runner.addresses[0][0]
    assert host == "127.0.0.1"
    assert f"serve --bg --https={rig.port} http://127.0.0.1:{rig.port}" in rig.calls()
    assert "funnel" not in rig.calls()
    assert rig.door.view()["address"] == f"{NAME}:{rig.port}"


async def test_no_tailscale_means_off(rig, monkeypatch):
    await rig.start(on=False)
    monkeypatch.setattr(phone_door, "tailscale_cli", lambda: "")
    view = await rig.door.switch(True)
    assert rig.door.runner is None and not view["on"] and "Tailscale" in view["problem"]


@pytest.mark.parametrize("status", [{"BackendState": "Stopped", "Self": {"DNSName": NAME, "UserID": 7}}, {"oops": 1}, "not json"])
async def test_unknown_tailscale_state_means_off(rig, status):
    await rig.start(on=False)
    (rig.ts / "status").write_text(status if isinstance(status, str) else json.dumps(status))
    view = await rig.door.switch(True)
    assert rig.door.runner is None and not view["on"] and view["problem"]


async def test_serve_failing_means_off(rig):
    await rig.start(on=False)
    (rig.ts / "serve-fails").write_text("")
    view = await rig.door.switch(True)
    assert rig.door.runner is None and not view["on"] and "HTTPS" in view["problem"]


@pytest.mark.parametrize("serve", [
    lambda p: {"Web": {f"{NAME}:{p}": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{p}"}}}}, "AllowFunnel": {f"{NAME}:{p}": True}},
    lambda p: {"Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": f"http://localhost:{p}"}}}}, "AllowFunnel": {f"{NAME}:443": True}},
    lambda p: {"TCP": {"8443": {"TCPForward": f"127.0.0.1:{p}"}}, "AllowFunnel": {f"{NAME}:8443": True}},
    lambda p: {"Foreground": {"x": {"Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{p}"}}}}, "AllowFunnel": {f"{NAME}:443": True}}}},
])
async def test_refuses_when_funnel_on(rig, serve):
    await rig.start(on=False)
    rig.serve(serve(rig.port))
    view = await rig.door.switch(True)
    assert rig.door.runner is None and "Funnel" in view["problem"]


async def test_funnel_for_something_else_is_not_ours(rig):
    await rig.start(on=False)
    rig.serve({"Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}},
                       f"{NAME}:{rig.port}": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{rig.port}"}}}},
               "AllowFunnel": {f"{NAME}:443": True}})
    await rig.door.switch(True)
    assert rig.door.runner is not None


async def test_funnel_turned_on_later_shuts_the_door(rig, monkeypatch):
    await rig.start()
    await rig.pair()
    rig.serve({"Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{rig.port}"}}}}, "AllowFunnel": {f"{NAME}:443": True}})
    monkeypatch.setattr(phone_door, "CHECK_S", 0.05)
    watching = asyncio.ensure_future(rig.door.watch())
    for _ in range(100):
        await asyncio.sleep(0.05)
        if rig.door.runner is None:
            break
    watching.cancel()
    assert rig.door.runner is None and "Funnel" in rig.door.problem and "shut" in rig.log()


async def test_off_forgets_every_phone_and_stops_sharing(rig):
    await rig.start()
    await rig.pair()
    view = await rig.door.switch(False)
    assert view == {**view, "on": False, "listening": False, "phones": []}
    assert f"serve --https={rig.port} off" in rig.calls()
    assert json.loads((rig.home / "phones.json").read_text()) == {"phones": []}


# ---------------------------------------------------------------------- pairing

async def test_pair_needs_code(rig):
    await rig.start()
    async with rig.http.post(rig.base + "/app/pair", json={"code": "ABCDEFGH"}) as r:
        assert r.status == 401  # nothing waiting
    code = rig.door.pair()["pairing"]["code"]
    async with rig.http.post(rig.base + "/app/pair", json={"name": "x"}) as r:
        assert r.status == 401
    async with rig.http.post(rig.base + "/app/pair", json={"code": "ZZZZ-ZZZZ"}) as r:
        assert r.status == 401
    async with rig.http.post(rig.base + "/app/pair", json={"code": code.lower(), "name": "My iPhone"}) as r:
        assert r.status == 200
        token = (await r.json())["token"]
    async with rig.http.post(rig.base + "/app/pair", json={"code": code}) as r:
        assert r.status == 401  # one use
    async with rig.http.get(rig.base + "/app/me", headers=rig.auth(token)) as r:
        assert r.status == 200 and (await r.json())["own"] is True
    assert [p["name"] for p in rig.door.view()["phones"]] == ["My iPhone"]


async def test_pair_code_dies_after_5_wrong(rig):
    await rig.start()
    code = rig.door.pair()["pairing"]["code"]
    for _ in range(5):
        async with rig.http.post(rig.base + "/app/pair", json={"code": "WRONGONE"}) as r:
            assert r.status == 401
    async with rig.http.post(rig.base + "/app/pair", json={"code": code}) as r:
        assert r.status == 401
    assert rig.door.view()["pairing"] is None and "five wrong pairing codes" in rig.log()


async def test_pair_window_expires(rig):
    await rig.start()
    code = rig.door.pair()["pairing"]["code"]
    rig.door.pairing["until"] = time.time() - 1
    async with rig.http.post(rig.base + "/app/pair", json={"code": code}) as r:
        assert r.status == 401


async def test_a_new_code_ends_the_old_one(rig):
    await rig.start()
    old = rig.door.pair()["pairing"]["code"]
    new = rig.door.pair()["pairing"]["code"]
    assert old != new
    async with rig.http.post(rig.base + "/app/pair", json={"code": old}) as r:
        assert r.status == 401


async def test_pairing_notifies_and_logs(rig):
    await rig.start()
    token = await rig.pair("Work phone")
    await asyncio.sleep(0.05)
    assert rig.told and "Work phone" in rig.told[0]
    assert "paired Work phone" in rig.log() and token not in rig.log()


async def test_pairing_is_not_reachable_through_the_door(rig):
    await rig.start()
    await rig.pair()
    rig.seen.clear()
    async with rig.http.post(rig.base + "/app/ken/api/phone-door", headers=rig.auth(), json={"do": "pair"}) as r:
        assert r.status == 404
    assert rig.seen == []


# ---------------------------------------------------------------------- tokens

async def test_token_stored_hashed(rig):
    await rig.start()
    token = await rig.pair()
    text = (rig.home / "phones.json").read_text()
    assert token not in text and token[:12] not in text and "kens-own-token" not in text
    assert stat.S_IMODE((rig.home / "phones.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((rig.home / "logs" / "phone-door.log").stat().st_mode) == 0o600


async def test_engine_token_is_not_a_phone_token_and_never_leaves(rig):
    await rig.start()
    await rig.pair()
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers=rig.auth("kens-own-token")) as r:
        assert r.status == 401
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers=rig.auth()) as r:
        assert r.status == 200
        assert "kens-own-token" not in str(r.headers) and "Set-Cookie" not in r.headers
    assert rig.seen[-1]["headers"]["authorization"] == "Bearer kens-own-token"  # the phone's token is swapped for Ken's own


async def test_no_token_and_wrong_token_refused(rig):
    await rig.start()
    await rig.pair()
    rig.seen.clear()
    for headers in ({}, rig.auth("nope")):
        async with rig.http.get(rig.base + "/app/ken/api/chats", headers=headers) as r:
            assert r.status == 401
        async with rig.http.get(rig.base + "/app/me", headers=headers) as r:
            assert r.status == 401
    assert rig.seen == []


async def test_remove_cuts_live_socket(rig):
    await rig.start()
    await rig.pair()
    async with rig.http.ws_connect(f"ws://127.0.0.1:{rig.port}/app/ken/api/events?token={rig.token}") as ws:
        assert (await ws.receive_json(timeout=5))["type"] == "hello"
        assert rig.seen[-1]["headers"]["x-ken-client"] == "phone" and "token" not in rig.seen[-1]["query"]
        rig.door.remove(rig.door.view()["phones"][0]["id"])
        msg = await ws.receive(timeout=1)
        assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED)
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers=rig.auth()) as r:
        assert r.status == 401
    assert "removed Test iPhone" in rig.log()


async def test_phone_signing_out_removes_itself(rig):
    await rig.start()
    await rig.pair()
    async with rig.http.post(rig.base + "/app/unpair", headers=rig.auth()) as r:
        assert r.status == 200
    async with rig.http.get(rig.base + "/app/me", headers=rig.auth()) as r:
        assert r.status == 401
    assert rig.door.view()["phones"] == []


@pytest.mark.parametrize("field, ago", [("paired", 91), ("seen", 31)])
async def test_token_expires(rig, field, ago):
    await rig.start()
    await rig.pair()
    rig.door._phones[0][field] = time.time() - ago * 86400
    rig.door._save()
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers=rig.auth()) as r:
        assert r.status == 401
    assert rig.door.view()["phones"] == []


@pytest.mark.parametrize("bad", ["", "{", '{"phones": "x"}', '{"phones": [{"id": 1}]}', "[]"])
async def test_bad_phones_file_means_no_phones(rig, bad):
    await rig.start()
    await rig.pair()
    (rig.home / "phones.json").write_text(bad)
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers=rig.auth()) as r:
        assert r.status == 401
    fresh = PhoneDoor(rig.home, rig.engine_port, port=free_port())
    assert fresh.view()["phones"] == []


async def test_a_phone_added_behind_the_doors_back_removes_every_phone(rig):
    """Something on the computer (say an AI that read a poisoned page) writes its own phone into the file."""
    import hashlib
    await rig.start()
    await rig.pair()
    data = json.loads((rig.home / "phones.json").read_text())
    data["phones"].append({"id": "evil", "name": "x", "hash": hashlib.sha256(b"planted").hexdigest(), "paired": time.time(), "seen": time.time()})
    (rig.home / "phones.json").write_text(json.dumps(data))
    for token in ("planted", rig.token):
        async with rig.http.get(rig.base + "/app/ken/api/chats", headers=rig.auth(token)) as r:
            assert r.status == 401
    await asyncio.sleep(0.05)
    assert rig.door.view()["phones"] == [] and rig.told and "changed by something other than Ken" in rig.told[-1]


# ---------------------------------------------------------------------- where a request may come from

async def test_host_allowlist(rig):
    await rig.start()
    await rig.pair()
    for host in ("evil.example", f"evil.example:{rig.port}", "127.0.0.1:1"):
        async with rig.http.get(rig.base + "/app/ken/api/chats", headers={**rig.auth(), "Host": host}) as r:
            assert r.status == 421
    for host in (f"{NAME}:{rig.port}", f"localhost:{rig.port}"):
        async with rig.http.get(rig.base + "/app/ken/api/chats", headers={**rig.auth(), "Host": host}) as r:
            assert r.status == 200


async def test_foreign_origin_refused_and_no_cors_headers(rig):
    await rig.start()
    await rig.pair()
    rig.seen.clear()
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers={**rig.auth(), "Origin": "https://evil.example"}) as r:
        assert r.status == 403
    async with rig.http.options(rig.base + "/app/ken/api/chats", headers={"Origin": f"https://{NAME}:{rig.port}", "Access-Control-Request-Method": "GET"}) as r:
        assert r.status == 404 and not [h for h in r.headers if h.lower().startswith("access-control")]
    assert rig.seen == []
    for origin in (f"https://{NAME}:{rig.port}", f"http://127.0.0.1:{rig.port}"):  # what the phone app's own socket sends
        async with rig.http.get(rig.base + "/app/ken/api/chats", headers={**rig.auth(), "Origin": origin}) as r:
            assert r.status == 200 and not [h for h in r.headers if h.lower().startswith("access-control")]


async def test_someone_else_on_the_tailnet_is_refused(rig):
    await rig.start()
    await rig.pair()
    via = {"X-Forwarded-For": "100.64.0.9"}
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers={**rig.auth(), **via, "Tailscale-User-Login": "other@example.com"}) as r:
        assert r.status == 403
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers={**rig.auth(), **via}) as r:
        assert r.status == 403  # through Tailscale with no login at all (a tagged machine)
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers={**rig.auth(), **via, "Tailscale-User-Login": OWNER}) as r:
        assert r.status == 200


async def test_caller_headers_dropped(rig):
    await rig.start()
    await rig.pair()
    sent = {**rig.auth(), "X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https", "Cookie": "ken_token=x", "x-ken-client": "phone",
            "x-ken-usage": '{"plan":"x"}', "X-Custom": "1", "x-ken-app": "1.1.2"}
    async with rig.http.get(rig.base + "/app/ken/api/meta?token=leak&x=1", headers=sent) as r:
        assert r.status == 200
    got = rig.seen[-1]
    assert not {"x-forwarded-host", "x-forwarded-proto", "x-forwarded-for", "cookie", "x-ken-client", "x-ken-usage", "x-custom", "origin"} & set(got["headers"])
    assert got["headers"]["x-ken-app"] == "1.1.2" and got["query"] == {"x": "1"}
    assert got["headers"]["host"] == f"127.0.0.1:{rig.engine_port}"


# ---------------------------------------------------------------------- what gets through

MAC_ONLY = [("POST", "/mcp/browser", None), ("POST", "/api/chats/home/files/paths", {"paths": ["/etc/passwd"]}),
            ("POST", "/api/agents/import", None), ("POST", "/api/phone", {"token": "1:abc"}), ("DELETE", "/api/phone", None),
            ("POST", "/api/phone/handoff", None), ("POST", "/api/setup", {"action": "token", "token": "x"}),
            ("POST", "/api/setup", {"action": "api-key", "key": "x"}), ("POST", "/api/setup", {"action": "disconnect"}),
            ("POST", "/api/setup", {"action": "start"}), ("POST", "/api/setup", {"code": "x"}), ("POST", "/api/setup", {"action": "use", "token": "x"}),
            ("POST", "/api/connections/email", {"address": "a@b.c"}), ("DELETE", "/api/connections/email", None), ("POST", "/api/open", {"path": "/"}),
            ("PUT", "/api/agents/home/keys/OPENAI", {"value": "x"}), ("GET", "/api/agents/home/keys", None), ("GET", "/api/agents/home/export", None),
            ("POST", "/api/telegram/update", None), ("GET", "/api/apps", None), ("GET", "/login", None), ("GET", "/", None),
            ("POST", "/api/command", {"text": "/timezone"}), ("PUT", "/api/engine-update", None), ("POST", "/api/runs", None),
            ("GET", "/api/voice/context", None), ("GET", "/api/chats/home/../../login", None), ("GET", "/api/chats/home%2Ffiles%2Fpaths", None),
            ("POST", "/api/chats/home/files%2Fpaths", None)]


@pytest.mark.parametrize("method, path, body", MAC_ONLY)
async def test_allowlist_refuses(rig, method, path, body):
    await rig.start()
    await rig.pair()
    rig.seen.clear()
    async with rig.http.request(method, rig.base + "/app/ken" + path, headers=rig.auth(), json=body) as r:
        assert r.status == 404
        assert "json" in r.headers["Content-Type"]  # the app shows the words, never a web page
    assert rig.seen == [], "the refused request reached Ken"
    assert "refused Test iPhone" in rig.log()


@pytest.mark.parametrize("method, path, body", [
    ("GET", "/api/chats", None), ("GET", "/api/meta", None), ("POST", "/api/chats/home/messages", {"text": "hi", "files": [], "client_id": "1"}),
    ("PUT", "/api/chats/home/runtime", {"model": "x"}), ("POST", "/api/voice", None), ("POST", "/api/voice/ask", {"request": "x"}),
    ("POST", "/api/voice/say", {"text": "x"}), ("POST", "/api/setup", {"action": "use", "ai": "claude"}), ("POST", "/api/setup", {"action": "skip-phone"}),
    ("POST", "/api/approvals/a1", {"decision": "approve"}), ("POST", "/api/runs/r1/stop", None), ("GET", "/api/about/home", None),
    ("PUT", "/api/about/home/memory/note.md", {"text": "x"}), ("PATCH", "/api/jobs/morning-brief", {"on": False}),
    ("POST", "/api/power", {"on": False}), ("GET", "/api/canvas/c1", None), ("GET", "/api/chats/home/preview/a%20b.pdf", None),
])
async def test_what_the_app_uses_gets_through(rig, method, path, body):
    await rig.start()
    await rig.pair()
    rig.seen.clear()
    async with rig.http.request(method, rig.base + "/app/ken" + path, headers=rig.auth(), json=body) as r:
        assert r.status == 200, await r.text()
    assert len(rig.seen) == 1 and rig.seen[0]["method"] == method
    if body is not None:
        assert json.loads(rig.seen[0]["body"]) == body


async def test_query_token_only_where_needed(rig):
    await rig.start()
    await rig.pair()
    q = f"token={rig.token}"
    async with rig.http.get(f"{rig.base}/app/ken/api/chats/home/files/clip.mp4?{q}", headers={"Range": "bytes=10-19"}) as r:
        assert r.status == 206 and await r.read() == bytes(range(10, 20)) and r.headers["Content-Range"].startswith("bytes 10-19/")
    async with rig.http.get(f"{rig.base}/app/ken/api/file?path=%2Ftmp%2Fx&preview=1&{q}") as r:  # as the app writes it
        assert r.status == 200
    assert rig.seen[-1]["query"] == {"path": "/tmp/x", "preview": "1"}  # the token is taken off before Ken sees the URL
    async with rig.http.put(f"{rig.base}/app/ken/api/chats/home/uploads/u1?offset=0&{q}", data=b"x" * 300_000) as r:
        assert r.status == 200 and (await r.json())["got"] == 300_000
    data = aiohttp.FormData()
    data.add_field("file", b"y" * 1000, filename="photo.jpg", content_type="image/jpeg")
    async with rig.http.post(f"{rig.base}/app/ken/api/chats/home/files?attach=1&{q}", data=data) as r:
        assert r.status == 200
    rig.seen.clear()
    for method, path in (("POST", "/api/chats/home/messages"), ("GET", "/api/chats"), ("POST", "/api/power"), ("GET", "/api/about/home")):
        async with rig.http.request(method, f"{rig.base}/app/ken{path}?{q}", json={}) as r:
            assert r.status == 401
    async with rig.http.get(f"{rig.base}/app/me?{q}") as r:
        assert r.status == 401
    assert rig.seen == []


async def test_rate_limit(rig):
    await rig.start()
    await rig.pair()
    for _ in range(phone_door.FAILS_PER_MIN):
        async with rig.http.get(rig.base + "/app/ken/api/chats", headers=rig.auth("guess")) as r:
            assert r.status == 401
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers=rig.auth("guess")) as r:
        assert r.status == 429 and int(r.headers["Retry-After"]) > 0
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers=rig.auth()) as r:
        assert r.status == 429  # the right token from the same place waits too
    rig.door.waits.clear()
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers=rig.auth()) as r:
        assert r.status == 200


async def test_too_many_sockets_from_one_phone(rig, monkeypatch):
    monkeypatch.setattr(phone_door, "MAX_SOCKETS", 2)
    await rig.start()
    await rig.pair()
    url = f"ws://127.0.0.1:{rig.port}/app/ken/api/events?token={rig.token}"
    a, b = await rig.http.ws_connect(url), await rig.http.ws_connect(url)
    with pytest.raises(aiohttp.WSServerHandshakeError) as e:
        await rig.http.ws_connect(url)
    assert e.value.status == 429
    await a.close(), await b.close()


async def test_engine_down_is_503_never_a_fallback(rig):
    await rig.start()
    await rig.pair()
    await rig.engine.cleanup()
    async with rig.http.get(rig.base + "/app/ken/api/chats", headers=rig.auth()) as r:
        assert r.status == 503 and "json" in r.headers["Content-Type"]


async def test_asking_for_the_sticks_voice_is_logged_with_how_it_went(rig):
    """The other everyday calls aren't logged one by one. This one is: when a stick stays silent, the first question is
    whether the phone asked for the sound at all, and what it was told."""
    await rig.start()
    await rig.pair()
    async with rig.http.post(f"{rig.base}/app/ken/api/voice/say", headers=rig.auth(), json={"text": "Paris."}) as r:
        assert r.status == 200
    async with rig.http.post(f"{rig.base}/app/ken/api/voice", headers=rig.auth(), data=b"sound") as r:
        assert r.status == 200
    lines = [line for line in rig.log().splitlines() if " voice " in line]
    assert len(lines) == 1 and "Test iPhone asked for an answer as sound for the stick: 200 after" in lines[0]
    assert "Paris" not in rig.log()


async def test_log_lines_have_no_secrets(rig):
    await rig.start()
    await rig.pair()
    async with rig.http.post(f"{rig.base}/app/ken/api/power?secret=in-the-url", headers=rig.auth(), json={"on": False}) as r:
        assert r.status == 200
    async with rig.http.post(f"{rig.base}/app/ken/api/phone?token={rig.token}", headers=rig.auth(), json={}) as r:
        assert r.status == 404
    rig.door.remove(rig.door.view()["phones"][0]["id"])
    log = rig.log()
    assert "did Test iPhone POST /api/power" in log and "refused Test iPhone POST /api/phone" in log and "removed Test iPhone" in log
    assert rig.token not in log and "in-the-url" not in log and "?" not in log and "kens-own-token" not in log


# ---------------------------------------------------------------------- Settings on the Mac

async def test_settings_routes(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from aiohttp.test_utils import TestClient, TestServer

    import web as kenweb
    rig = Rig(tmp_path, monkeypatch)
    await rig.start(on=False)
    app = kenweb.WebApp(MagicMock(), rig.home, "rev", None)
    client = TestClient(TestServer(app.build()))
    await client.start_server()
    try:
        headers = {"Authorization": f"Bearer {app.token}"}
        r = await client.post("/api/phone-door", json={"do": "on"}, headers=headers)
        assert r.status == 400  # no door here (hosted, or an app listening beyond this computer)
        app.phone_door = rig.door
        assert (await client.post("/api/phone-door", json={"do": "on"})).status == 401
        view = await (await client.post("/api/phone-door", json={"do": "on"}, headers=headers)).json()
        assert view["on"] and view["listening"]
        view = await (await client.post("/api/phone-door", json={"do": "pair"}, headers=headers)).json()
        assert len(view["pairing"]["code"]) == 9 and view["pairing"]["link"].startswith(f"kenapp://mac?at={NAME}:{rig.port}&code=")
        assert view["pairing"]["qr"].startswith("<svg")
        await rig.pair()
        view = await (await client.get("/api/phone-door", headers=headers)).json()
        assert view["pairing"] is None and len(view["phones"]) == 1 and "hash" not in view["phones"][0]
        view = await (await client.post("/api/phone-door", json={"do": "remove", "id": view["phones"][0]["id"]}, headers=headers)).json()
        assert view["phones"] == []
        view = await (await client.post("/api/phone-door", json={"do": "off"}, headers=headers)).json()
        assert not view["on"] and not view["listening"]
    finally:
        await client.close()
        await rig.stop()
