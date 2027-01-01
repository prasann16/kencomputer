"""Chrome's "Allow remote debugging?" box, asked at most once per Chrome start: jobs get a Chrome of Ken's own and
keep out of theirs, the box is clicked for them while a first call waits, and Ken's own Chrome closes when unused."""
import asyncio
import sys
import textwrap

import pytest

import chrome_allow
import engine as engine_mod
import ken_mcp

from test_engine import engine  # noqa: F401  (the fixture)

# A stand-in for chrome-devtools-mcp: a call only comes back once "allow" exists (someone clicked Allow).
SERVER = textwrap.dedent('''
    import json, os, sys, time
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        if msg["method"] == "tools/call":
            while not os.path.exists(sys.argv[1]):
                time.sleep(0.05)
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"content": []}}), flush=True)
''')


def call(n):
    return {"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": "list_pages", "arguments": {}}}


async def stop(server):
    if server.proc and server.proc.returncode is None:
        server.proc.kill()
        await server.proc.wait()


async def test_a_job_gets_kens_own_chrome_and_theirs_under_another_name(engine):
    engine.tools = lambda only, backend: {t: {"is": t} for t in sorted(only)}
    assert engine.job_tools("home") == engine.agent_tools("home")  # no Chrome of Ken's own here: as before
    engine.own_browser = lambda: {"is": "own"}
    tools = engine.job_tools("home")
    assert tools["browser"] == {"is": "own"} and tools["their_chrome"] == {"is": "browser"}
    job_session = engine._session_tools("home", job=True)
    assert job_session() == tools
    assert engine.agent_tools("home")["browser"] == {"is": "browser"}  # the chat itself keeps their Chrome
    assert "their_chrome" in engine_mod.JOB_BROWSER and "A job has a hidden Chrome" in engine.system("home")
    engine.create_agent("Reader")
    (engine.agents_dir / "reader/tools.json").write_text('{"use": ["email"]}')
    assert "their_chrome" not in engine.job_tools("reader") and "browser" not in engine.job_tools("reader")
    engine.browser_changed()
    with pytest.raises(engine_mod._BrowserChanged):
        job_session()


def test_kens_own_chrome_is_hidden_empty_and_only_beside_theirs(monkeypatch, tmp_path):
    import bot
    script = tmp_path / "mcp.js"
    script.write_text("")
    monkeypatch.setenv("KEN_NODE", "/usr/bin/node")
    monkeypatch.setenv("KEN_BROWSER_MCP", str(script))
    monkeypatch.delenv("KEN_PLATFORM", raising=False)
    theirs, own = bot.browser_command()["browser"], bot.own_browser_command()
    assert "--autoConnect" in theirs["args"]
    assert "--autoConnect" not in own["args"] and "--headless" in own["args"] and "--isolated" in own["args"]
    assert not any(a.startswith("--userDataDir") for a in own["args"])
    assert [a for a in own["args"] if a.startswith("--workspace=")] == [a for a in theirs["args"] if a.startswith("--workspace=")]
    kept = bot.their_chrome(theirs["args"])
    assert kept["keep"] == bot.KEN_HOME and bot.their_chrome(own["args"]) == {}  # only their Chrome needs keeping
    monkeypatch.setenv("KEN_CHROME_ALLOW", "0")
    assert bot.their_chrome(theirs["args"])["allow"] is None
    monkeypatch.setenv("KEN_JOB_BROWSER", "theirs")
    assert bot.own_browser_command() == {}
    assert "never with a script" in bot.BROWSER_PROMPT


async def test_allow_is_clicked_for_them_while_the_first_call_waits(tmp_path, monkeypatch):
    monkeypatch.setattr(ken_mcp, "ALLOW_EVERY", 0.05)
    allow, tries = tmp_path / "allow", []

    def click():
        tries.append(1)
        if len(tries) == 3:  # the box can be reached on the third look (say, the screen was locked before)
            allow.write_text("")
            return 1
        return 0

    server = ken_mcp.SharedServer(sys.executable, ["-c", SERVER, str(allow)], allow=click)
    try:
        reply = await asyncio.wait_for(server.handle(call(1)), 20)
        assert reply["result"] == {"content": []} and server.attached and len(tries) >= 3
        await asyncio.sleep(0.2)
        looked = len(tries)
        await asyncio.wait_for(server.handle(call(2)), 20)
        await asyncio.sleep(0.3)
        assert len(tries) == looked  # once Chrome has let Ken in, nothing is looked for or clicked
    finally:
        await stop(server)


async def test_kens_own_chrome_is_stopped_when_no_job_has_used_it_for_a_while(tmp_path):
    allow = tmp_path / "allow"
    allow.write_text("")
    server = ken_mcp.SharedServer(sys.executable, ["-c", SERVER, str(allow)], idle=0.3)
    try:
        await asyncio.wait_for(server.handle(call(1)), 20)
        first = server.proc
        await asyncio.sleep(0.15)
        await asyncio.wait_for(server.handle(call(2)), 20)  # used again: the wait starts over
        await asyncio.sleep(0.2)
        assert first.returncode is None
        await asyncio.wait_for(first.wait(), 10)
        again = await asyncio.wait_for(server.handle(call(3)), 20)  # and the next job just starts it again
        assert again["result"] == {"content": []} and server.proc is not first
    finally:
        await stop(server)


def test_clicking_allow_does_nothing_where_it_cannot(monkeypatch):
    assert chrome_allow.click_allow(0) == 0  # no Chrome found on the port
    monkeypatch.setattr(chrome_allow, "allowed", lambda: False)  # not a Mac, or Ken may not press buttons
    assert chrome_allow.click_allow(12345) == 0
    assert chrome_allow.listener(1) == 0


async def test_only_the_installed_app_goes_to_their_chrome_unasked(monkeypatch):
    import bot
    import connections

    class Server:
        closed = False
        allow, calls, kept = staticmethod(lambda: 0), [], None

        async def ready(self, start=True):
            return self.kept

        async def handle(self, msg):
            self.calls.append(msg["params"]["name"])

    monkeypatch.setattr(chrome_allow, "allowed", lambda: True)
    monkeypatch.setattr(connections, "browser_listening", lambda key: key == "chrome")
    monkeypatch.delenv("KEN_APP_VERSION", raising=False)
    server = Server()
    await bot.reach_chrome(server)  # a checkout, a test
    assert server.calls == []
    monkeypatch.setenv("KEN_APP_VERSION", "1.0.0")
    server.kept = {"serverInfo": {}}
    await bot.reach_chrome(server)  # the keeper still holds the connection: nothing to ask Chrome for
    assert server.calls == []
    server.kept = None
    await bot.reach_chrome(server)  # nothing held (Chrome or the computer has just started): connect now
    assert server.calls == ["list_pages"]
    server.calls.clear()
    server.allow = None  # Ken can't click Allow here: wait for the first real browser call, as before
    await bot.reach_chrome(server)
    assert server.calls == []
