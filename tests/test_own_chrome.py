"""Ken's own Chrome window (own_chrome.py): opt-in, connects by address so Chrome never asks to allow it,
started by Ken when it isn't running, and back to their everyday Chrome when it won't start. No Chrome is
started here: the launch and the port are stand-ins."""
import asyncio
import http.server
import json
import sys
import threading

import pytest

import own_chrome


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    for name in ("KEN_BROWSER_URL", "KEN_BROWSER_PROFILE", "KEN_CHROME_PORT", "KEN_PLATFORM", "KEN_NODE", "KEN_BROWSER_MCP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KEN_HOME", str(tmp_path))
    monkeypatch.setattr(own_chrome, "WAIT", 0.6)
    own_chrome.reset()
    yield
    own_chrome.reset()


def mcp(monkeypatch, tmp_path):
    script = tmp_path / "mcp.js"
    script.write_text("")
    monkeypatch.setenv("KEN_NODE", "/usr/bin/node")
    monkeypatch.setenv("KEN_BROWSER_MCP", str(script))


def reach():
    """How the browser tool is told to reach Chrome: its arguments without the script and the folders it may read."""
    import bot
    args = bot.browser_command()["browser"]["args"][1:]
    assert any(a.startswith("--workspace=") for a in args)  # either Chrome, Ken can still attach and save files
    return [a for a in args if not a.startswith("--workspace=")]


def fake_chrome(body=b'{"Browser": "Chrome/150.0.0.0"}'):
    """Something answering /json/version on a loopback port, as a debuggable Chrome does."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/json/version" else 404)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ------------------------------------------------------------------ the switch

def test_off_unless_asked_for(monkeypatch, tmp_path):
    mcp(monkeypatch, tmp_path)
    monkeypatch.setattr(own_chrome, "launch", lambda port: pytest.fail("started Chrome with the setting off"))
    assert own_chrome.setting() == ("", False) and not own_chrome.ensure()
    assert reach() == ["--autoConnect"]


def test_own_profile_connects_by_address(monkeypatch, tmp_path):
    mcp(monkeypatch, tmp_path)
    monkeypatch.setenv("KEN_BROWSER_PROFILE", "own")
    assert own_chrome.setting() == ("http://127.0.0.1:9333", True)
    assert reach() == ["--browserUrl=http://127.0.0.1:9333"]
    monkeypatch.setenv("KEN_CHROME_PORT", "9444")
    assert reach() == ["--browserUrl=http://127.0.0.1:9444"]


def test_a_chrome_they_start_themselves(monkeypatch, tmp_path):
    mcp(monkeypatch, tmp_path)
    server, url = fake_chrome()
    monkeypatch.setenv("KEN_BROWSER_URL", url + "/")
    monkeypatch.setattr(own_chrome, "launch", lambda port: pytest.fail("Ken only connects to a Chrome named by address"))
    assert own_chrome.setting() == (url, False) and own_chrome.ensure()
    assert reach() == [f"--browserUrl={url}"]
    server.shutdown()
    server.server_close()
    assert not own_chrome.ensure()  # it's gone: their everyday Chrome, and Ken still doesn't start one
    assert reach() == ["--autoConnect"]


@pytest.mark.parametrize("url", ["http://192.168.1.20:9333", "http://0.0.0.0:9333", "https://example.com:9222",
                                 "ws://127.0.0.1:9333", "http://127.0.0.1", "nonsense", "http://127.0.0.1:port"])
def test_only_a_chrome_on_this_computer(monkeypatch, url):
    monkeypatch.setenv("KEN_BROWSER_URL", url)
    assert own_chrome.setting() == ("", False) and own_chrome.connect_args() == ["--autoConnect"]


def test_a_computer_in_the_cloud_keeps_its_own_browser(monkeypatch, tmp_path):
    import bot
    mcp(monkeypatch, tmp_path)
    chromium = tmp_path / "chromium"
    chromium.write_text("")
    for name, value in (("KEN_PLATFORM", "agent37"), ("KEN_BROWSER", "1"), ("KEN_CHROMIUM", str(chromium)), ("KEN_BROWSER_PROFILE", "own")):
        monkeypatch.setenv(name, value)
    args = bot.browser_command()["browser"]["args"]
    assert "--headless" in args and not any(a.startswith("--browserUrl") for a in args)


def test_ken_is_told_whose_browser_it_is(monkeypatch, tmp_path):
    import bot
    mcp(monkeypatch, tmp_path)
    monkeypatch.setattr(bot, "platform", lambda: "mac")
    assert bot.where_facts()["browser"] == "theirs"
    monkeypatch.setenv("KEN_BROWSER_PROFILE", "own")
    assert bot.where_facts()["browser"] == "kens"
    assert "sign in once in Ken's Chrome window" in bot.OWN_CHROME_PROMPT and "Allow remote" not in bot.OWN_CHROME_PROMPT


# ------------------------------------------------------------------ start it, or use the one that's there

def test_reuses_a_chrome_that_is_already_there(monkeypatch):
    server, url = fake_chrome()
    monkeypatch.setenv("KEN_BROWSER_PROFILE", "own")
    monkeypatch.setenv("KEN_CHROME_PORT", url.rsplit(":", 1)[1])
    monkeypatch.setattr(own_chrome, "launch", lambda port: pytest.fail("started a second Chrome"))
    assert own_chrome.ensure() and own_chrome.connect_args() == [f"--browserUrl={url}"]
    server.shutdown()
    server.server_close()


def test_starts_chrome_when_nothing_is_listening(monkeypatch):
    port, started, servers = free_port(), [], []
    monkeypatch.setenv("KEN_BROWSER_PROFILE", "own")
    monkeypatch.setenv("KEN_CHROME_PORT", str(port))

    def launch(p):
        started.append(p)
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"Browser": "Chrome/150"}).encode())

            def log_message(self, *a):
                pass
        servers.append(http.server.HTTPServer(("127.0.0.1", p), Handler))
        threading.Thread(target=servers[0].serve_forever, daemon=True).start()
        return True

    monkeypatch.setattr(own_chrome, "launch", launch)
    assert own_chrome.ensure() and started == [port]
    assert own_chrome.ensure() and started == [port]  # still there: not started twice
    servers[0].shutdown()
    servers[0].server_close()


def test_the_launch_is_loopback_only_with_its_own_profile(monkeypatch, tmp_path):
    ran = {}
    monkeypatch.setattr(own_chrome, "chrome_binary", lambda: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    monkeypatch.setattr(own_chrome.subprocess, "Popen", lambda argv, **kw: ran.update(argv=argv, kw=kw))
    assert own_chrome.launch(9333)
    argv = ran["argv"]
    assert argv[0].endswith("Google Chrome") and "--remote-debugging-port=9333" in argv
    assert f"--user-data-dir={tmp_path / 'chrome-profile'}" in argv
    assert "--no-first-run" in argv and "--no-default-browser-check" in argv
    addresses = [a for a in argv if a.startswith("--remote-debugging-address")]
    assert addresses == ["--remote-debugging-address=127.0.0.1"]  # never every network card
    assert ran["kw"]["start_new_session"]  # outlives a Ken restart
    if sys.platform != "win32":
        assert (tmp_path / "chrome-profile").stat().st_mode & 0o777 == 0o700  # their logins live there


def test_something_else_on_the_port_is_not_chrome():
    server, url = fake_chrome(b"<html>a dev server</html>")
    assert not own_chrome.listening(url)
    server.shutdown()
    server.server_close()


# ------------------------------------------------------------------ when it won't start

def test_no_chrome_installed_falls_back_to_theirs(monkeypatch, caplog):
    monkeypatch.setenv("KEN_BROWSER_PROFILE", "own")
    monkeypatch.setenv("KEN_CHROME_PORT", str(free_port()))
    monkeypatch.setattr(own_chrome, "chrome_binary", lambda: None)
    with caplog.at_level("WARNING", logger="ken"):
        assert not own_chrome.ensure()
        assert not own_chrome.ensure()
    assert own_chrome.connect_args() == ["--autoConnect"]
    said = [r.message for r in caplog.records if "Chrome" in r.message]
    assert len(said) == 1 and "isn't installed" in said[0] and "--autoConnect" in said[0]  # said once, clearly


def test_a_port_that_never_opens_falls_back_and_waits_before_trying_again(monkeypatch, caplog):
    started = []
    monkeypatch.setenv("KEN_BROWSER_PROFILE", "own")
    monkeypatch.setenv("KEN_CHROME_PORT", str(free_port()))
    monkeypatch.setattr(own_chrome, "launch", lambda port: started.append(port) or True)
    with caplog.at_level("WARNING", logger="ken"):
        assert not own_chrome.ensure()
    assert "didn't open" in caplog.text and own_chrome.connect_args() == ["--autoConnect"]
    assert not own_chrome.ensure() and len(started) == 1  # not a new Chrome on every browser call
    monkeypatch.setattr(own_chrome, "RETRY", 0)
    assert not own_chrome.ensure() and len(started) == 2  # but again later


def test_back_to_kens_chrome_once_it_answers(monkeypatch):
    port = free_port()
    monkeypatch.setenv("KEN_BROWSER_PROFILE", "own")
    monkeypatch.setenv("KEN_CHROME_PORT", str(port))
    monkeypatch.setattr(own_chrome, "launch", lambda p: False)
    assert not own_chrome.ensure() and own_chrome.connect_args() == ["--autoConnect"]
    monkeypatch.setattr(own_chrome, "listening", lambda url: True)
    assert own_chrome.ensure() and own_chrome.connect_args() == [f"--browserUrl=http://127.0.0.1:{port}"]


# ------------------------------------------------------------------ the pieces that lean on it

def test_settings_shows_kens_chrome_as_connected(monkeypatch, tmp_path):
    import connections
    monkeypatch.setattr(connections, "chrome_profile", lambda: tmp_path)  # their everyday Chrome: not listening
    server, url = fake_chrome()
    monkeypatch.setenv("KEN_BROWSER_URL", url)
    assert connections.chrome_connected()
    server.shutdown()
    server.server_close()
    assert not connections.chrome_connected()


def test_the_shared_server_restarts_when_the_way_in_changes(tmp_path):
    """The browser tool's arguments are fixed when it starts: when Ken's Chrome comes or goes, it starts again."""
    from ken_mcp import SharedServer

    script = tmp_path / "server.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if 'id' in m:\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {'args': sys.argv[1:]}}), flush=True)\n")
    way = ["--browserUrl=http://127.0.0.1:9333"]

    async def run():
        server = SharedServer(sys.executable, [str(script), *way], prepare=lambda: [str(script), *way])
        assert (await server.ready())["args"] == ["--browserUrl=http://127.0.0.1:9333"]
        first = server.proc
        assert (await server.handle({"id": 1, "method": "tools/list"}))["result"]["args"] == way and server.proc is first
        way[:] = ["--autoConnect"]  # Ken's Chrome went away
        assert (await server.handle({"id": 2, "method": "tools/list"}))["result"]["args"] == ["--autoConnect"]
        assert server.proc is not first and first.returncode is not None
        server.proc.terminate()
        await server.proc.wait()

    asyncio.run(run())
