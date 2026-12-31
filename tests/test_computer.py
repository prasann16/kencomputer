"""Both brains use the same local Mac. Tests never request TCC permissions, capture a screen or post events."""
import asyncio
import base64
import io
import json
import tempfile
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

import computer
import freefall_control
import ken_plugins
import mac_control as mac
from brains import describe_tool
from codex_brain import mcp_config
from test_engine import engine  # noqa: F401
from test_hosted import signed_in
from web import WebApp


@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.setattr(ken_plugins, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.delenv("KEN_COMPUTER_USE", raising=False)
    for name, result in (("confirm", True), ("request_permissions", None),
                         ("target", mac.Target(1, 2000, 1000, 90, "Notes", (5, 5), (25, 30))), ("capture", (b"screen", (1440, 720))),
                         ("perform", None)):
        monkeypatch.setattr(mac, name, Mock(return_value=result))
    return computer.Computer("builtin")


def install(engine, base="http://127.0.0.1", token="test"):
    engine.plugins.connect(base, token)
    engine.plugins.change("computer", "builtin")
    return engine.plugins.installed["computer"].plugin


def ask(desktop, name="mac_screen", **args):
    return desktop._call(desktop.turn, name, args)


@pytest.mark.parametrize("hosted", [True, False])
async def test_loopback_startup(engine, desktop, monkeypatch, unused_tcp_port, hosted):
    if hosted:
        monkeypatch.setenv("KEN_PLATFORM", "hosting")
    else:
        monkeypatch.delenv("KEN_PLATFORM", raising=False)
    engine.kv_set("plugin:computer", "builtin")
    app = WebApp(engine, engine.home)
    await app.start("127.0.0.1", unused_tcp_port)
    try:
        if hosted:
            assert not engine.plugins.view() and not engine.plugins.servers()
        else:
            config = engine.plugins.servers()["ken_plugin_computer"]
            assert config["url"] == f"http://127.0.0.1:{unused_tcp_port}/mcp/plugins/computer"
            assert not engine.plugins.installed["computer"].active
        mac.confirm.assert_not_called()
        mac.capture.assert_not_called()
    finally:
        await app.runner.cleanup()


async def test_mcp_over_http(engine, aiohttp_client, desktop):
    app, client = await signed_in(engine, aiohttp_client)
    path = "/mcp/plugins/computer"
    assert (await client.post(path, json={})).status == 404
    install(engine, str(client.make_url("/")).rstrip("/"), app.token)
    assert (await client.post(path, json={})).status == 403  # browser cookie alone isn't enough
    config = engine.plugins.servers()["ken_plugin_computer"]
    async with create_mcp_http_client(headers=config["headers"]) as http:
        async with streamable_http_client(config["url"], http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                assert {t.name for t in (await session.list_tools()).tools} == {"mac_screen", "mac_input"}
                assert (await session.call_tool("mac_screen", {})).is_error
                mac.confirm.assert_not_called()
                engine.plugins.begin("Open Notes", "codex")
                first = await session.call_tool("mac_screen", {})
                assert first.content[1].type == "image" and first.content[1].data == "c2NyZWVu"
                args = {"action": "click", "x": 720, "y": 180, "frame": first.content[0].text.split()[1].rstrip(",")}
                assert not (await session.call_tool("mac_input", args)).is_error
                assert mac.perform.call_args.args[:2] == ("click", (720, 180, 0))
                assert (await session.call_tool("mac_input", args)).is_error  # replay
                mac.confirm.assert_called_once_with("Open Notes", "ChatGPT", False)
                mac.perform.assert_called_once()


@pytest.mark.parametrize("backend", ["codex", "claude"])
async def test_only_direct_main_replies(engine, desktop, backend, monkeypatch):
    desktop = install(engine)
    engine.brain.name = backend
    session = engine._chat_session("home")
    assert desktop.prompt in session.system()
    server = engine.plugins.servers()["ken_plugin_computer"]
    assert session.mcp_fn()["ken_plugin_computer"] == server
    assert mcp_config(session.mcp_fn())["ken_plugin_computer"]["http_headers"] == server["headers"]
    assert "ken_plugin_computer" not in engine.job_tools("home")
    agent = engine.create_agent("Other")["id"]
    assert "ken_plugin_computer" not in engine._chat_session(agent).mcp_fn()
    seen = []

    async def probe(*args):
        seen.append(desktop.turn.request if desktop.turn else None)

    monkeypatch.setattr(session, "ask", probe)
    await engine.send_message("home", "Use Notes", via="app")
    assert desktop.turn is None
    await engine.send_message("home", "scheduled", via="app", job={"name": "scheduled"})
    await engine.send_message("home", "background", via="background")
    assert seen == ["Use Notes", None, None]
    assert describe_tool("mac_input", {"text": "private"}) == describe_tool("mcp__ken_plugin_computer__mac_screen", {}) == "Using your Mac"


def test_rejection_revocation_and_expiry(desktop):
    desktop.begin("Open Notes", "claude")
    mac.confirm.return_value = False
    for _ in range(2):
        assert ask(desktop)["isError"]
    mac.confirm.assert_called_once_with("Open Notes", "Claude", False)
    mac.request_permissions.assert_not_called()
    mac.capture.assert_not_called()
    mac.confirm.return_value = True
    desktop.begin("Open Notes", "claude")
    ask(desktop)
    desktop.turn.expires = 0
    assert ask(desktop, "mac_input", frame=desktop.turn.frame[0], action="key", key="cmd+n")["isError"]
    mac.perform.assert_not_called()
    mac.capture.assert_called_once()
    desktop.end()
    assert ask(desktop)["isError"]


async def test_stop_during_confirmation_and_overlapping_calls(engine, desktop):
    desktop = install(engine)
    desktop.begin("Open Notes", "claude")
    started, release = threading.Event(), threading.Event()

    def confirm(*args):
        started.set()
        return release.wait(5)

    mac.confirm.side_effect = confirm
    pending = asyncio.create_task(asyncio.to_thread(ask, desktop))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        assert ask(desktop)["isError"]
        await engine.stop_chat("home")
    finally:
        release.set()
    assert (await pending)["isError"]
    mac.capture.assert_not_called()
    mac.request_permissions.assert_not_called()


def test_stale_or_changed_focus_and_missing_permissions(desktop):
    desktop.begin("Open Notes", "claude")
    assert ask(desktop, "mac_input", action="type", text="blind")["isError"]
    mac.confirm.assert_not_called()
    ask(desktop)
    frame, size, target, taken, data = desktop.turn.frame
    desktop.turn.frame = (frame, size, target, taken - 31, data)
    reply = ask(desktop, "mac_input", frame=frame, action="key", key="return")
    assert not reply["isError"] and "No input sent" in reply["content"][0]["text"]
    ask(desktop)
    mac.target.return_value = (1, 2000, 1000, 91, "Mail")
    reply = ask(desktop, "mac_input", frame=desktop.turn.frame[0], action="type", text="hello")
    assert not reply["isError"] and "No input sent" in reply["content"][0]["text"]
    mac.target.side_effect = PermissionError("locked")
    assert ask(desktop)["isError"]
    mac.target.side_effect = None
    assert ask(desktop)["isError"]
    mac.perform.assert_not_called()


@pytest.mark.parametrize("args", [dict(action="type", text="line\nreturn"), dict(action="key", key="bogus+x"),
                                  dict(action="type", text="x" * 501), dict(action="click", x=True, y=0),
                                  dict(action="click", x=1, y=720), dict(action="scroll", x=0, y=4, lines=-26),
                                  dict(action="move", x=-1, y=1), dict(action="shell")])
def test_invalid_action(args):
    with pytest.raises(ValueError):
        computer.action(args, (1440, 720))


@pytest.mark.parametrize("key,code,freefall", [("delete", 117, "forwarddelete"), ("backspace", 51, "backspace")])
@pytest.mark.parametrize("prefix,flags", [("", 0), ("cmd+shift+", (1 << 20) | (1 << 17))])
def test_delete_direction_matches_on_both_drivers(key, code, freefall, prefix, flags):
    kind, value = computer.action({"action": "key", "key": prefix + key}, (320, 200))
    assert mac.shortcut(value) == (code, flags)
    assert freefall_control._command(kind, value) == "press " + prefix + freefall


def test_keyboard_and_scaled_pointer(monkeypatch):
    monkeypatch.setattr(mac, "_check_session", Mock())
    cg = Mock()
    monkeypatch.setattr(mac, "_load", lambda: (None, Mock(), cg))
    target = mac.Target(1, 2000, 1000, 90, "Notes", (10, 50), (25, 75), object(), object())
    monkeypatch.setattr(mac, "target", lambda: target)
    mac.perform("double_click", (720, 180, 0), target, (1440, 720), lambda: None)
    events = cg.CGEventCreateMouseEvent.call_args_list
    assert [call.args[1] for call in events] == [5, 1, 2, 1, 2]
    assert all(call.args[2].x == 1000 and call.args[2].y == 250 for call in events)
    mac.perform("key", "cmd+space", target, (1440, 720), lambda: None)
    assert cg.CGEventCreateKeyboardEvent.call_args.args == (None, 49, False)
    assert cg.CGEventSetFlags.call_args.args[1] == 1 << 20
    mac.perform("type", "Hi 👋", target, (1440, 720), lambda: None)
    assert cg.CGEventKeyboardSetUnicodeString.call_args.args[1:] == (5, "Hi 👋".encode("utf-16-le"))
    cg.reset_mock()
    for unseen in (target._replace(field_position=(2200, 10)), target._replace(field_position=None, window_position=None)):
        monkeypatch.setattr(mac, "target", lambda: unseen)
        with pytest.raises(ValueError, match="main display"):
            mac.perform("key", "return", unseen, (1440, 720), lambda: None)
    cg.CGEventPost.assert_not_called()


def test_typing_tracks_field_identity_and_double_click_can_focus_another_window(monkeypatch):
    cg = Mock()
    monkeypatch.setattr(mac, "_load", lambda: (None, Mock(), cg))
    monkeypatch.setattr(mac, "_check_session", Mock())
    before = mac.Target(1, 2000, 1000, 90, "Notes", (5, 5), (25, 30), object(), object())
    after = before._replace(title="Draft", field_position=(25, 60))
    moved = after._replace(field=object())
    monkeypatch.setattr(mac, "target", Mock(side_effect=[before, after, after, before, moved]))
    text = "👋" * 10 + "some more text"
    mac.perform("type", text, before, (1440, 720), lambda: None)
    events = cg.CGEventKeyboardSetUnicodeString.call_args_list
    assert max(event.args[1] for event in events) <= 20
    assert b"".join(event.args[2] for event in events[::2]) == text.encode("utf-16-le")
    with pytest.raises(ValueError, match="Focus changed"):
        mac.perform("type", text, before, (1440, 720), lambda: None)
    assert cg.CGEventKeyboardSetUnicodeString.call_count == 8  # only the first chunk of the second attempt
    monkeypatch.setattr(mac, "target", Mock(side_effect=[before, before, moved]))
    mac.perform("double_click", (90, 90, 0), before, (1440, 720), lambda: None)
    assert [call.args[1] for call in cg.CGEventCreateMouseEvent.call_args_list] == [5, 1, 2, 1, 2]


@pytest.mark.parametrize("stop", ["corner", "revoked", "focus"])
@pytest.mark.parametrize("kind,after_move", [("move", False), ("click", False), ("scroll", False),
                                              ("click", True), ("scroll", True)])
def test_pointer_rechecks_before_dispatch(monkeypatch, kind, stop, after_move):
    cg = Mock()
    monkeypatch.setattr(mac, "_load", lambda: (None, Mock(), cg))
    expected = mac.Target(1, 2000, 1000, 90, "Notes", None, None)
    focus = [expected] if after_move else []
    checks = [None] if after_move else []
    monkeypatch.setattr(mac, "target", Mock(side_effect=focus + [expected._replace(pid=91)]
                                          if stop == "focus" else None, return_value=expected))
    monkeypatch.setattr(mac, "_check_session", Mock(side_effect=checks + [PermissionError("corner")] if stop == "corner" else None))
    check = Mock(side_effect=checks + [PermissionError("revoked")] if stop == "revoked" else None)
    with pytest.raises(ValueError if stop == "focus" else PermissionError):
        mac.perform(kind, (90, 90, 1), expected, (1440, 720), check)
    assert [call.args[1] for call in cg.CGEventCreateMouseEvent.call_args_list] == ([5] if after_move else [])
    cg.CGEventCreateScrollWheelEvent2.assert_not_called()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS frameworks")
def test_frameworks_load_without_access():
    mac._load()


async def test_browser_change_revokes_mac_and_preserves_send_now_boundary(engine, desktop, monkeypatch):
    from unittest.mock import AsyncMock
    from engine import _BrowserChanged

    desktop = install(engine)
    session = engine._chat_session("home")
    engine.plugins.begin("Use Notes", "claude")
    turn = desktop.turn
    session.busy = True
    engine._turn_browsers["home"] = previous = engine.browser_generation
    engine.browser_changed()
    assert turn.stopped and desktop.turn is None
    with pytest.raises(_BrowserChanged):
        session.mcp_fn()

    engine.queued["home"] = [1]
    monkeypatch.setattr(session, "interrupt", AsyncMock())
    assert await engine.send_now("home")
    session.interrupt.assert_awaited_once()
    assert engine._cut_short["home"] == previous != engine.browser_generation
    session.busy = False
    assert "ken_plugin_computer" in engine._chat_session("home").mcp_fn()
    await asyncio.gather(*engine._bg)


async def test_plugin_lifecycle(engine, desktop, aiohttp_client):
    app, client = await signed_in(engine, aiohttp_client)
    url = "/api/plugins/computer"
    assert (await client.get("/api/plugins")).status == 404
    engine.plugins.connect("http://127.0.0.1", app.token)
    items = await (await client.get("/api/plugins")).json()
    assert (await (await client.get("/api/meta")).json())["plugins"]
    assert not (await (await client.get("/api/meta", headers={"x-ken-client": "phone"})).json())["plugins"]
    assert items[0]["id"] == "computer" and items[0]["installed"] is None
    original = engine._chat_session("home")
    assert desktop.prompt not in original.system() and "ken_plugin_computer" not in original.mcp_fn()
    for data in ({}, {"option": "other"}, {"option": None}):
        assert (await client.put(url, json=data)).status == 400
    assert (await client.put(url + "2", json={"option": "builtin"})).status == 404
    assert (await client.put(url, json={"option": "builtin"}, headers={"x-ken-client": "phone"})).status == 404
    assert not engine.plugins.installed
    assert (await client.put(url, json={"option": "builtin"})).status == 200
    session = engine._chat_session("home")
    assert session is not original and desktop.prompt in session.system()
    server = engine.plugins.installed["computer"]
    assert server.key not in await (await client.get("/api/plugins")).text()
    engine.plugins.begin("Open Notes", "claude")
    turn = server.plugin.turn
    updated = await (await client.put(url, json={"option": "freefall"})).json()
    assert updated[0]["installed"] == "freefall" and turn.stopped and not server.active
    assert session.mcp_fn()["ken_plugin_computer"] == server.config  # reconnect cannot get the new key
    assert session.mcp_fn()["ken_plugin_computer"] != engine.plugins.servers()["ken_plugin_computer"]
    restored = ken_plugins.Plugins(engine.kv_get, engine.kv_set)
    restored.connect("http://127.0.0.1", app.token)
    assert restored.installed["computer"].plugin.driver == "freefall"
    old = engine.plugins.installed["computer"]
    engine.plugins.begin("Use Notes", "codex")
    turn = old.plugin.turn
    assert (await client.delete(url)).status == 200 and turn.stopped
    removed = engine._chat_session("home")
    assert removed is not session and desktop.prompt not in removed.system() and "ken_plugin_computer" not in removed.mcp_fn()
    restored.connect("http://127.0.0.1", app.token)
    assert restored.installed == {}
    path = "/mcp/plugins/computer"
    assert (await client.post(path, headers=old.config["headers"], json={})).status == 404
    assert (await client.put(url, json={"option": "freefall"})).status == 200
    assert (await client.post(path, headers=old.config["headers"], json={})).status == 403
    await asyncio.gather(*engine._bg)


def jpeg(shade=0, patch=None):
    import av
    data = io.BytesIO()
    with av.open(data, mode="w", format="mjpeg") as picture:
        stream = picture.add_stream("mjpeg", rate=1)
        stream.width, stream.height, stream.pix_fmt = 320, 200, "yuvj420p"
        frame = av.VideoFrame(320, 200, "yuvj420p")
        for i, plane in enumerate(frame.planes):
            pixels = bytearray([shade if i == 0 else 128]) * plane.buffer_size
            if i == 0 and patch:
                x, y, w, h = patch
                for row in range(y, y + h):
                    offset = row * plane.line_size + x
                    pixels[offset:offset + w] = bytes([220]) * w
            plane.update(pixels)
        for packet in stream.encode(frame) + stream.encode():
            picture.mux(packet)
    return base64.b64encode(data.getvalue()).decode()


@pytest.mark.parametrize("kind,args", [("click", {"x": 80, "y": 45}), ("type", {"text": "Draft"})])
def test_freefall_same_size_different_screen_requires_reconsideration(desktop, kind, args):
    desktop.driver = "freefall"
    desktop.begin("Use Notes", "codex")
    before, after = jpeg(), jpeg(200)
    request = desktop.turn.freefall._request = Mock(side_effect=[
        {"mode": "drive", "seq": 7, "jpeg": before}, {"mode": "drive", "seq": 8, "jpeg": after}])
    ask(desktop)
    frame = desktop.turn.frame[0]
    reply = ask(desktop, "mac_input", frame=frame, action=kind, **args)
    assert not reply["isError"] and "No input sent" in reply["content"][0]["text"]
    assert reply["content"][1]["data"] == after and desktop.turn.frame[0] != frame
    assert [call.args[0] for call in request.call_args_list] == ["observe", "observe"]


@pytest.mark.skipif(sys.platform == "win32", reason="Unix control socket")
async def test_freefall_uses_connected_app_and_never_falls_back(desktop):
    calls, picture = [], jpeg()
    mode = "dry-run"

    async def bridge(reader, writer):
        request = json.loads(await reader.readline())
        calls.append(request)
        assert request["token"] == "a" * 64
        result = {"mode": mode, "jpeg": picture, "seq": 10} if request["op"] == "observe" else ["type (ok)"]
        writer.write(json.dumps({"value": result}).encode() + b"\n")
        await writer.drain()
        writer.close()

    desktop.driver = "freefall"
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        path = Path(directory) / "control-8765.sock"
        path.with_suffix(".token").write_text("a" * 64)
        async with await asyncio.start_unix_server(bridge, path):
            for mode in ("dry-run", "guide", "background", "drive"):
                desktop.begin("Use Notes", "claude")
                desktop.turn.freefall.sock = path
                calls.clear()
                screen = await asyncio.to_thread(ask, desktop)
                assert mode in screen["content"][0]["text"] and desktop.turn.frame[1] == (320, 200)
                result = await asyncio.to_thread(ask, desktop, "mac_input", frame=desktop.turn.frame[0],
                                                 action="type", text='say "hi"')
                commands = [c["lines"] for c in calls if c["op"] == "act"]
                if mode in ("dry-run", "guide"):
                    assert result["isError"] and not commands
                else:
                    assert not result.get("isError") and commands == [['type "say \\"hi\\""']]
        assert (await asyncio.to_thread(ask, desktop))["isError"]
    mac.confirm.assert_called_with("Use Notes", "Claude", True)
    mac.request_permissions.assert_not_called()
    mac.perform.assert_not_called()
    mac.capture.assert_not_called()


def test_pointer_tolerates_distant_clock_but_checks_target_and_major_changes():
    base = base64.b64decode(jpeg(70))
    clock = base64.b64decode(jpeg(70, (2, 2, 12, 12)))
    caret = base64.b64decode(jpeg(70, (10, 10, 1, 12)))
    assert not computer.changed(base, caret, "type", "text")
    assert not computer.changed(base, clock, "click", (180, 90, 0))
    assert computer.changed(base, clock, "click", (12, 12, 0))
    assert computer.changed(base, base64.b64decode(jpeg(150)), "click", (180, 90, 0))


@pytest.mark.parametrize("layout", ["com.apple.keylayout.French", "", "com.apple.keylayout.ABC"])
async def test_letter_shortcuts_fail_closed_on_unverified_layouts(desktop, monkeypatch, layout):
    monkeypatch.setattr(mac, "keyboard_layout", lambda: layout)
    desktop.begin("Open Notes", "codex")
    await desktop.call("mac_screen", {})
    result = await desktop.call("mac_input", {"frame": desktop.turn.frame[0], "action": "key", "key": "cmd+a"})
    assert mac.perform.called == (layout == "com.apple.keylayout.ABC")
    assert not result["isError"] if mac.perform.called else "keyboard layout" in result["content"][0]["text"]


@pytest.mark.parametrize("last", [None, ValueError("changing"), PermissionError("locked")])
def test_after_input_retry_only_capture(desktop, last):
    desktop.begin("Open Notes", "claude")
    ask(desktop)
    turn = desktop.turn
    view = turn.observe()
    turn.observe = Mock(side_effect=[view, ValueError("changing"), last or view])
    result = ask(desktop, "mac_input", frame=turn.frame[0], action="click", x=8, y=8)
    mac.perform.assert_called_once()
    assert turn.observe.call_count == 3
    if last:
        assert result["isError"] and "Do not repeat" in result["content"][0]["text"]
        assert turn.frame is None
    else:
        assert not result["isError"] and turn.frame


async def test_stop_side_answer_and_stop_run_have_distinct_scope(engine, desktop):
    desktop = install(engine)
    engine.plugins.begin("Use Notes", "claude")
    engine._answering["home"] = [asyncio.Event()]
    engine.handed["home"] = "run"
    await engine.stop_chat("home")
    assert desktop.turn is not None
    await engine.stop_chat("home", from_run=True)
    assert desktop.turn is None


@pytest.mark.parametrize("backend", ["claude", "codex"])
async def test_busy_followup_gets_fresh_consent_for_its_own_request(engine, desktop, monkeypatch, backend):
    from unittest.mock import AsyncMock

    desktop = install(engine)
    engine.brain.name = backend
    session = engine._chat_session("home")
    first, queued, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
    turns = []

    async def ask_main(*args):
        session.busy = True
        turns.append(desktop.turn)
        try:
            assert not (await desktop.call("mac_screen", {}))["isError"]
            if len(turns) == 1:
                first.set()
                await finish.wait()
        finally:
            session.busy = False

    monkeypatch.setattr(session, "ask", ask_main)
    monkeypatch.setattr(session, "steer", AsyncMock(return_value=True))
    monkeypatch.setattr(engine, "_reply_aside", AsyncMock(return_value=False))
    one = asyncio.create_task(engine.send_message("home", "Use Notes", via="app"))
    try:
        await asyncio.wait_for(first.wait(), 3)
        two = asyncio.create_task(engine.send_message("home", "Use Calendar", via="app", steer=True,
                                                      waiting=lambda on: queued.set() if on else None))
        await asyncio.wait_for(queued.wait(), 3)
        session.steer.assert_not_awaited()
        assert len(turns) == 1 and turns[0].stopped and not two.done()
    finally:
        finish.set()
        await one
    await asyncio.wait_for(two, 3)
    assert turns[0] is not turns[1] and all(turn.stopped for turn in turns)
    assert [call.args[0] for call in mac.confirm.call_args_list] == ["Use Notes", "Use Calendar"]


def test_layout_is_queried_afresh_each_time(monkeypatch):
    layouts = Mock(side_effect=[SimpleNamespace(stdout="com.apple.keylayout.ABC\n"),
                                SimpleNamespace(stdout="com.apple.keylayout.French\n"), OSError("unavailable")])
    monkeypatch.setattr(mac.subprocess, "run", layouts)
    assert [mac.keyboard_layout() for _ in range(3)] == ["com.apple.keylayout.ABC", "com.apple.keylayout.French", ""]


def test_freefall_disconnected_after_dispatch_never_replays(monkeypatch):
    import socket
    from unittest.mock import MagicMock

    app = freefall_control.Freefall()
    app.mode, app.token = "drive", "a" * 64
    channel = MagicMock()
    channel.recv.side_effect = [b"", b'{"value":true}\n']
    factory = MagicMock()
    factory.return_value.__enter__.return_value = channel
    monkeypatch.setattr(socket, "socket", factory)
    with pytest.raises(PermissionError, match="Input may have been sent"):
        app.perform("key", "return", lambda: None)
    assert [json.loads(c.args[0])["op"] for c in channel.sendall.call_args_list] == ["act", "stop"]
