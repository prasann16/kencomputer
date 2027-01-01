"""The one browser server every chat shares (ken_mcp.SharedServer): a first call their Chrome is holding up with its
"Allow remote debugging?" box says so instead of hanging, and goes through once they click."""
import asyncio
import sys
import textwrap

import pytest

import connections
import ken_mcp

# A stand-in for chrome-devtools-mcp: answers the hello at once, and each call only once "allow" exists.
SERVER = textwrap.dedent('''
    import json, os, sys, time
    allow = sys.argv[1]
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        if msg["method"] == "tools/call":
            while not os.path.exists(allow):
                time.sleep(0.05)
            out = {"content": [{"type": "text", "text": "pages: 1"}]}
        else:
            out = {"serverInfo": {"name": "fake"}, "capabilities": {}}
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": out}), flush=True)
''')


def call(n):
    return {"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": "list_pages", "arguments": {}}}


@pytest.mark.parametrize("browser", ["chrome", "dia"])
async def test_a_call_held_for_approval_names_the_browser_and_goes_through_once_allowed(tmp_path, monkeypatch, browser):
    monkeypatch.setattr(connections, "browser_listening", lambda key: key == browser)
    monkeypatch.setattr(ken_mcp, "FIRST_CALL", 0.5)
    allow = tmp_path / "allow"
    server = ken_mcp.SharedServer(sys.executable, ["-c", SERVER, str(allow)], browser_key=browser)
    try:
        held = await asyncio.wait_for(server.handle(call(1)), 10)  # nobody has clicked Allow
        assert held["id"] == 1 and held["result"]["isError"] and "Allow" in held["result"]["content"][0]["text"]
        assert connections.BROWSERS[browser]["name"] in held["result"]["content"][0]["text"]
        proc = server.proc
        again = await asyncio.wait_for(server.handle(call(2)), 10)  # still nobody: said again, the server left alone
        assert again["result"]["isError"] and server.proc is proc and proc.returncode is None

        allow.write_text("")  # they click Allow: the calls left waiting come back, and that's noticed
        for _ in range(100):
            if server.attached:
                break
            await asyncio.sleep(0.05)
        assert server.attached
        monkeypatch.setattr(ken_mcp, "FIRST_CALL", 0.0001)  # from here a call is never cut short, however long it takes
        ok = await asyncio.wait_for(server.handle(call(3)), 10)
        assert ok == {"jsonrpc": "2.0", "id": 3, "result": {"content": [{"type": "text", "text": "pages: 1"}]}}
        assert server.proc is proc  # one server, so one connection to Chrome, the whole time
    finally:
        if server.proc and server.proc.returncode is None:
            server.proc.kill()
            await server.proc.wait()
