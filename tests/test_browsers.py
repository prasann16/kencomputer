"""Browser selection, handoff and Safari consent without using anyone's personal browser."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import bot
import connections
import safari
from connections import Connections


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.delenv("KEN_PLATFORM", raising=False)
    monkeypatch.setattr(connections, "browser_installed", lambda k: k in ("chrome", "dia", "safari", "edge"))
    monkeypatch.setattr(connections, "browser_listening", lambda k: k == "dia")
    monkeypatch.setattr(bot, "CONNECTIONS", Connections(tmp_path))
    monkeypatch.setattr(bot, "KEN_HOME", tmp_path)
    monkeypatch.setattr(bot, "SHARED_MCP", {})
    return bot.CONNECTIONS


def test_mac_detects_apps_not_profiles(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    installed = tmp_path / "Applications/Dia.app/Contents/Info.plist"
    installed.parent.mkdir(parents=True)
    installed.touch()
    (tmp_path / "Library/Application Support/Arc/User Data").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(Path, "is_file", lambda p: p == installed)
    assert connections.browser_installed("dia")
    assert not connections.browser_installed("arc")
    assert connections.browser_profile("dia") == tmp_path / "Library/Application Support/Dia/User Data"


def test_linux_detection_and_windows_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(connections.shutil, "which", lambda name: name == "brave-browser")
    assert connections.browser_installed("brave")
    assert not connections.browser_installed("edge")
    assert not {"safari", "dia"} & connections.browser_choices().keys()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    exe = tmp_path / "Microsoft/Edge/Application/msedge.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    assert connections.browser_installed("edge")
    assert connections.browser_profile("edge") == tmp_path / "Microsoft/Edge/User Data"


async def test_selected_browser_persists_and_drives_tools(local, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("KEN_NODE", "node")
    monkeypatch.setenv("KEN_BROWSER_MCP", __file__)
    local.save({"emails": [{"address": "test@example.com", "password": "private"}]})
    assert local.status()["browser"]["id"] == "chrome"
    state = await local.choose_browser("dia")
    assert Connections(tmp_path).browser() == "dia"
    assert state["browser"]["connected"] and not state["chrome"]
    assert [b["id"] for b in state["browser"]["choices"]] == ["chrome", "dia", "safari", "edge"]
    assert local.load()["emails"][0]["password"] == "private"
    assert "private" not in str(state)
    args = bot.browser_command()["browser"]["args"]
    assert "--autoConnect" in args and f"--userDataDir={connections.browser_profile('dia')}" in args
    assert not bot.their_chrome(args)
    assert "--isolated" in bot.own_browser_command()["args"]
    assert not any(a.startswith("--userDataDir") for a in bot.own_browser_command()["args"])
    assert "dia" in bot.browser_mcp()["browser"]["args"]
    assert "own Dia" in bot.browser_prompt() and "Chrome" not in bot.browser_prompt()
    monkeypatch.setattr(connections, "browser_installed", lambda k: k == "chrome")
    assert local.status()["browser"]["missing"] == "Dia"
    assert local.status()["browser"]["id"] == ""
    for key in ("dia", "brave", "../other", "http://example.org"):
        with pytest.raises(ValueError):
            await local.choose_browser(key)
    monkeypatch.setenv("KEN_PLATFORM", "test")
    assert local.status()["browser"] is None
    with pytest.raises(ValueError):
        await local.choose_browser("chrome")


async def test_switch_retires_old_browser_url_and_process(local, monkeypatch):
    monkeypatch.setattr(bot.ENGINE, "chat_tools", {"home": ("old",)})
    app = SimpleNamespace(shared={}, token="test")
    monkeypatch.setattr(bot, "browser_command", lambda: {"browser": bot.external_server("safari", bot.KEN_HOME)})
    local.on_browser_change = lambda: bot.share_browser(app, "http://localhost")
    initial = bot.ENGINE.browser_generation
    await local.on_browser_change()
    assert bot.ENGINE.browser_generation == initial
    old_url = bot.browser_mcp()["browser"]["url"]
    old = app.shared[app.browser_route]
    try:
        reply = await old.handle({"id": 1, "method": "tools/list"})
        assert {t["name"] for t in reply["result"]["tools"]} == {"new_page", "take_snapshot", "click", "fill", "close_page"}
        bot.ENGINE.chat_tools["home"] = ("old",)
        await local.choose_browser("edge")
        assert not bot.ENGINE.chat_tools
        assert bot.ENGINE.browser_generation == initial + 1
        assert old.proc.returncode is not None
        assert old_url != bot.browser_mcp()["browser"]["url"]
        assert old_url.rsplit("/", 1)[1] not in app.shared
        assert "error" in await old.handle({"id": 2, "method": "tools/list"})
    finally:
        await old.close()


async def test_safari_requires_explicit_access_and_owns_its_windows(local, monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError

    scripts = []

    async def run(body):
        scripts.append(body)
        return "ken-ready" if "ken-ready" in body else "71"

    monkeypatch.setattr(safari, "run_script", run)
    monkeypatch.setattr(sys, "platform", "darwin")
    await local.choose_browser("safari")
    assert "safari" in bot.browser_command()["browser"]["args"]
    assert "Safari" in bot.browser_prompt() and "remote debugging" not in bot.browser_prompt()
    server = safari.safari_server(local)
    with pytest.raises(ToolError, match="Connect Safari"):
        await server.call_tool("new_page", {"url": "https://example.com"})
    assert not scripts
    assert (await local.choose_browser("safari", "connect"))["browser"]["connected"]
    assert "about:blank" in scripts[0]
    with pytest.raises(ToolError):
        await server.call_tool("new_page", {"url": "file:///tmp/test"})
    await server.call_tool("new_page", {"url": "https://example.com"})
    with pytest.raises(ToolError):
        await server.call_tool("close_page", {"page_id": 72})
    await server.call_tool("take_snapshot", {"page_id": 71})
    assert "window id 71" in scripts[-1]
    await local.choose_browser("safari", "disconnect")
    with pytest.raises(ToolError, match="Connect Safari"):
        await server.call_tool("take_snapshot", {"page_id": 71})


@pytest.mark.parametrize("tool", ["take_snapshot", "close_page", "click", "fill"])
async def test_safari_rejects_replacement_tab_in_same_window(local, monkeypatch, tool):
    """Run the actual injected JS. A personal tab can be the sole tab at the exact same URL."""
    from mcp.server.mcpserver.exceptions import ToolError

    local.save({"browser": "safari", "safari_connected": True})
    server = safari.safari_server(local)
    url = "https://example.com/"
    tab = {"name": "", "title": "Original", "href": url}

    def evaluate(js):
        # A page read, title change or input action on a replacement tab must fail this test.
        harness = """
            const tab = JSON.parse(process.argv[1]);
            const location = new URL(tab.href), window = {name:tab.name};
            const history = {replaceState: (_, __, href) => location.href = href};
            const document = {title:tab.title, querySelectorAll:() => []};
            const result = eval(process.argv[2]);
            console.log(JSON.stringify({result, name:window.name, title:document.title, href:location.href}));
        """
        state = json.loads(subprocess.check_output(["node", "-e", harness, json.dumps(tab), js], text=True))
        result = state.pop("result")
        tab.update(state)
        return result

    async def run(body):
        assert "close w" not in body
        assert "count of tabs of w" in body
        js, _ = json.JSONDecoder().raw_decode(body.split("do JavaScript ", 1)[1])
        if "return wid" in body:
            # A same-origin replacement during loading cannot acquire the marker.
            assert evaluate(js) is False and tab["name"] == ""
            tab["href"], _ = json.JSONDecoder().raw_decode(body.split("properties {URL:", 1)[1])
            # A normal HTTP redirect retains the fragment even if the host changes.
            tab["href"] = tab["href"].replace("https://example.com/", "https://www.example.com/")
            assert evaluate(js) and tab["href"] == "https://www.example.com/"
            return "71"
        assert "window id 71" in body
        result = evaluate(js)
        if "close (" in body:
            assert 'close (first tab of w whose name is "ken-close-' in body
        return result

    monkeypatch.setattr(safari, "run_script", run)
    await server.call_tool("new_page", {"url": url})
    await server.call_tool("take_snapshot", {"page_id": 71})
    tab = {"name": "", "title": "Personal", "href": "https://www.example.com/"}
    args = {"page_id": 71}
    if tool in ("click", "fill"):
        args["uid"] = "old-0"
    if tool == "fill":
        args["value"] = "test"
    with pytest.raises(ToolError, match="tab changed"):
        await server.call_tool(tool, args)
    assert tab == {"name": "", "title": "Personal", "href": "https://www.example.com/"}
    with pytest.raises(ToolError, match="Open a new page"):
        await server.call_tool("close_page", {"page_id": 71})


@pytest.mark.skipif(sys.platform == "win32", reason="Safari scripts use POSIX process groups")
async def test_switch_stops_outstanding_browser_child(tmp_path):
    import asyncio
    from ken_mcp import SharedServer

    # Like osascript, this child would outlive the MCP process if only its parent stopped.
    ran = tmp_path / "ran"
    child = "import time, pathlib, sys; time.sleep(1); pathlib.Path(sys.argv[1]).touch()"
    script = """
import json, subprocess, sys
hello = json.loads(input())
subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2]])
print(json.dumps({"jsonrpc":"2.0", "id":hello["id"], "result":{}}), flush=True)
sys.stdin.read()
"""
    server = SharedServer(sys.executable, ["-c", script, child, str(ran)])
    try:
        await server.ready()
    finally:
        await server.close()
    await asyncio.sleep(1.1)
    assert not ran.exists()


def responding_browser_server():
    from ken_mcp import SharedServer

    script = """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if "id" in msg:
        print(json.dumps({"jsonrpc":"2.0", "id":msg["id"], "result":{"ok":True}}), flush=True)
"""
    return SharedServer(sys.executable, ["-c", script], browser_key="chrome")


async def test_stale_browser_port_is_rejected_before_each_action(tmp_path, monkeypatch):
    import os
    import socket

    monkeypatch.setattr(connections, "browser_profile", lambda key: tmp_path / key)
    monkeypatch.setattr(connections, "_mac_listener_matches", lambda key, port: True)
    monkeypatch.setattr(connections, "_linux_listener_matches", lambda key, port: True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]

        def publish(key, stamp):
            file = tmp_path / key / "DevToolsActivePort"
            file.parent.mkdir()
            file.write_text(f"{port}\n/devtools/browser\n")
            os.utime(file, (stamp, stamp))

        publish("chrome", 100)
        server = responding_browser_server()
        try:
            call = {"id": 1, "method": "tools/call"}
            assert (await server.handle(call))["result"]["ok"]
            publish("edge", 200)
            assert not connections.browser_listening("chrome")
            assert connections.browser_listening("edge")
            assert "error" in await server.handle(call)
        finally:
            await server.close()


def test_safari_handles_links_and_selects_without_silent_side_effects():
    harness = """
const assert = require('node:assert/strict');
const token = 'page', index = 0, location = new URL('https://local.test/');
let events = 0;
const node = {isConnected:true, matches: s => s === 'select', dispatchEvent: () => events++,
    selectedIndex:0, options:['Spain','Portugal'].map((label,index) => ({
      value:['es','pt'][index], index, label, matches: () => false
    }))};
const window = {__kenSnapshot:{token, nodes:[node]}};
function act(action, value) {""" + safari.ACTION + """
}
assert.match(act('fill','missing'), /No change/);
assert.equal(node.selectedIndex, 0);
assert.equal(events, 0);
assert.match(act('fill','Portugal'), /Done/);
assert.equal(node.selectedIndex, 1);
assert.equal(events, 2);
for (const [url, target] of [['https://other.test/', ''], ['https://local.test/', '_blank']]) {
  node.closest = () => Object.assign(new URL(url), {target});
  assert.ok(act('click').includes('new_page: ' + url));
}
"""
    subprocess.run(["node", "-e", harness], check=True)


async def test_linux_rejects_reused_port_outside_known_profiles(tmp_path, monkeypatch):
    import socket

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(connections, "browser_profile", lambda key: tmp_path / key)
    proc = tmp_path / "proc"
    owner = proc / "42"
    (owner / "fd").mkdir(parents=True)
    (proc / "net").mkdir()
    profile = tmp_path / "chrome"
    profile.mkdir()
    check = connections._linux_listener_matches
    monkeypatch.setattr(connections, "_linux_listener_matches", lambda key, port: check(key, port, proc))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        (profile / "DevToolsActivePort").write_text(f"{port}\n/devtools/browser\n")
        (proc / "net/tcp").write_text(f"0: 0100007F:{port:04X} 00000000:0000 0A 0:0 00:0 0 1000 0 456\n")
        (profile / "SingletonSocket").symlink_to("/tmp/browser/SingletonSocket")
        (proc / "net/unix").write_text(
            "0: 2 0 00010000 0001 01 123 /tmp/browser/SingletonSocket\n"
            "0: 2 0 00010000 0001 01 789 /tmp/custom/SingletonSocket\n")
        (owner / "fd/6").symlink_to("socket:[123]")
        (owner / "fd/7").symlink_to("socket:[456]")
        (owner / "exe").symlink_to("/opt/microsoft/msedge/msedge")
        (owner / "cmdline").write_bytes(b"msedge\0--user-data-dir=/custom/edge\0")
        assert not connections.browser_listening("chrome")  # no lock
        (profile / "SingletonLock").symlink_to(f"{socket.gethostname()}-42")
        (owner / "cmdline").write_bytes(b"msedge\0")
        assert not connections.browser_listening("chrome")  # wrong executable
        (owner / "exe").unlink()
        (owner / "exe").symlink_to("/opt/google/chrome/chrome")
        (owner / "cmdline").write_bytes(b"chrome\0--user-data-dir=/custom/chrome\0")
        assert not connections.browser_listening("chrome")  # same app, wrong profile
        (owner / "cmdline").write_bytes(b"chrome\0")
        server = responding_browser_server()
        try:
            call = {"id": 1, "method": "tools/call"}
            assert connections.browser_listening("chrome")
            assert (await server.handle(call))["result"]["ok"]
            # A different profile can reuse both the PID and port without an
            # explicit --user-data-dir. Its profile socket still differs.
            (owner / "fd/6").unlink()
            (owner / "fd/6").symlink_to("socket:[789]")
            assert not connections.browser_listening("chrome")
            assert "error" in await server.handle(call)
            (owner / "fd/6").unlink()
            (owner / "fd/6").symlink_to("socket:[123]")
            (profile / "SingletonSocket").unlink()
            assert not connections.browser_listening("chrome")  # missing profile evidence
            (profile / "SingletonSocket").symlink_to("/tmp/browser/SingletonSocket")
            (owner / "fd/7").unlink()
            assert not connections.browser_listening("chrome")  # different PID owns the listener
        finally:
            await server.close()


def test_chrome_is_reached_exactly_as_before_the_picker(local, tmp_path, monkeypatch):
    """The keeper holding their one allowed connection to Chrome is known by the server's options
    (browser_keeper.identity). An update that changed them would end it, and Chrome would ask again."""
    script = tmp_path / "mcp.js"
    script.write_text("")
    monkeypatch.setenv("KEN_NODE", "/usr/bin/node")
    monkeypatch.setenv("KEN_BROWSER_MCP", str(script))
    chrome = bot.browser_command()["browser"]
    assert chrome["args"] == [str(script), "--autoConnect", *(f"--workspace={f}" for f in bot.browser_folders())]
    assert bot.their_chrome(chrome["args"])["keep"] == tmp_path


async def test_kens_own_chrome_never_opens_their_profile_and_needs_a_chrome(local, tmp_path, monkeypatch):
    script = tmp_path / "mcp.js"
    script.write_text("")
    monkeypatch.setenv("KEN_NODE", "/usr/bin/node")
    monkeypatch.setenv("KEN_BROWSER_MCP", str(script))
    monkeypatch.delenv("KEN_JOB_BROWSER", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(bot, "browser_installed", lambda key: False)
    assert bot.own_browser_command()  # Chrome chosen (the default): offered as before the picker, whatever is found
    await local.choose_browser("dia")
    assert any(a.startswith("--userDataDir=") for a in bot.browser_command()["browser"]["args"])
    assert bot.own_browser_command() == {}  # the server can only start a Chrome: without one, a job uses their browser
    monkeypatch.setattr(bot, "browser_installed", lambda key: key == "chrome")
    own = bot.own_browser_command()["args"]
    assert "--headless" in own and "--isolated" in own and not [a for a in own if "userDataDir" in a or a == "--autoConnect"]
