"""The browser server under a keeper (browser_keeper.py): it outlives the engine, so a restart of Ken is not a
new connection to Chrome, which would be a new "Allow remote debugging?" box."""
import asyncio
import json
import os
import sys
import textwrap
from pathlib import Path

import pytest

import browser_keeper
import ken_mcp

pytestmark = pytest.mark.skipif(not hasattr(asyncio, "start_unix_server"), reason="needs unix sockets")

# A stand-in for chrome-devtools-mcp: each start is one "connection to Chrome", written down as a line in a file.
SERVER = textwrap.dedent('''
    import json, os, sys, time
    with open(sys.argv[1], "a") as f:
        f.write(str(os.getpid()) + "\\n")
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        if msg["method"] == "tools/call":
            time.sleep(float(msg["params"]["arguments"].get("wait", 0)))
            out = {"content": [{"type": "text", "text": "server " + str(os.getpid())}]}
        else:
            out = {"serverInfo": {"name": "fake"}, "capabilities": {}}
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": out}), flush=True)
''')


def call(n, **arguments):
    return {"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": "list_pages", "arguments": arguments}}


def engine(home, starts, *extra):
    """What one run of Ken's engine has: its own SharedServer."""
    return ken_mcp.SharedServer(sys.executable, ["-c", SERVER, str(starts), *extra], keep=home)


async def stop_keeper(home):
    note = browser_keeper._note(home)
    if note.get("socket"):
        try:
            reader, writer = await asyncio.open_unix_connection(note["socket"])
            writer.write(browser_keeper.STOP)
            await asyncio.wait_for(reader.read(), 10)
            writer.close()
        except OSError:
            pass


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


async def test_a_restarted_engine_finds_the_same_server_so_chrome_is_not_asked_again(tmp_path):
    starts = tmp_path / "starts"
    try:
        first = engine(tmp_path, starts)
        said = (await asyncio.wait_for(first.handle(call(1)), 20))["result"]["content"][0]["text"]
        keeper = browser_keeper._note(tmp_path)["pid"]
        await first.close()  # the engine stops (an update, a restart): only its end of the socket closes

        second = engine(tmp_path, starts)
        assert await asyncio.wait_for(second.ready(start=False), 20)  # taken up at start, before any call
        again = await asyncio.wait_for(second.handle(call(1)), 20)
        assert again["id"] == 1 and again["result"]["content"][0]["text"] == said  # the very same server
        assert len(starts.read_text().split()) == 1 and browser_keeper._note(tmp_path)["pid"] == keeper
    finally:
        await stop_keeper(tmp_path)
    for _ in range(100):
        if not alive(keeper) and not browser_keeper.note_file(tmp_path).exists():
            break
        await asyncio.sleep(0.05)
    assert not alive(keeper) and not alive(int(said.split()[1]))  # told to stop, it takes the server with it


async def test_switching_browsers_retires_keeper_and_pending_calls(tmp_path):
    server = engine(tmp_path, tmp_path / "starts")
    try:
        await server.ready()
        pid = int((tmp_path / "starts").read_text())
        pending = asyncio.create_task(server.handle(call(1, wait=10)))
        await asyncio.sleep(0.1)
        assert not pending.done()
        await asyncio.wait_for(server.close(retire=True), 8)
        assert "error" in await pending
        assert not alive(pid) and not browser_keeper.note_file(tmp_path).exists()
        assert "error" in await server.handle(call(2))
    finally:
        await stop_keeper(tmp_path)


async def test_switch_before_startup_reconnect_retires_detached_keeper(tmp_path):
    starts = tmp_path / "starts"
    first = engine(tmp_path, starts)
    try:
        await first.ready()
        pid = int(starts.read_text())
        await first.close()
        second = engine(tmp_path, starts)
        await asyncio.wait_for(second.close(retire=True), 8)
        assert not alive(pid) and not browser_keeper.note_file(tmp_path).exists()
        assert starts.read_text().split() == [str(pid)]
    finally:
        await stop_keeper(tmp_path)


async def test_an_answer_meant_for_the_last_engine_is_not_taken_for_this_ones(tmp_path):
    starts = tmp_path / "starts"
    try:
        first = engine(tmp_path, starts)
        await asyncio.wait_for(first.handle(call(1)), 20)
        slow = asyncio.create_task(first.handle(call(2, wait=1.0)))
        await asyncio.sleep(0.2)
        first.proc.terminate()  # the engine goes while its call is still running in the server
        await asyncio.wait_for(slow, 10)

        second = engine(tmp_path, starts)
        quick = await asyncio.wait_for(second.handle(call(7)), 20)  # waits its turn behind the slow one
        assert quick["id"] == 7 and "server" in quick["result"]["content"][0]["text"]
        assert not second.pending and len(starts.read_text().split()) == 1
    finally:
        await stop_keeper(tmp_path)


async def test_other_options_or_a_new_server_version_replace_the_keeper(tmp_path):
    starts = tmp_path / "starts"
    try:
        first = engine(tmp_path, starts)
        await asyncio.wait_for(first.handle(call(1)), 20)
        old = browser_keeper._note(tmp_path)["pid"]
        second = engine(tmp_path, starts, "--other-option")
        await asyncio.wait_for(second.handle(call(1)), 20)
        assert browser_keeper._note(tmp_path)["pid"] != old and not alive(old)
        assert len(starts.read_text().split()) == 2
    finally:
        await stop_keeper(tmp_path)


async def test_nothing_is_started_just_by_looking_for_a_keeper(tmp_path):
    server = engine(tmp_path, tmp_path / "starts")
    assert await server.ready(start=False) is None
    assert server.proc is None and not browser_keeper.note_file(tmp_path).exists() and not (tmp_path / "starts").exists()


async def test_with_no_engine_for_long_enough_the_keeper_stops(tmp_path, monkeypatch):
    monkeypatch.setenv("KEN_BROWSER_KEEP_SECONDS", "0.3")
    starts = tmp_path / "starts"
    first = engine(tmp_path, starts)
    await asyncio.wait_for(first.handle(call(1)), 20)
    keeper = browser_keeper._note(tmp_path)["pid"]
    await asyncio.sleep(0.8)
    assert alive(keeper)  # an engine is connected: it stays, however long
    first.proc.terminate()
    for _ in range(100):
        if not alive(keeper):
            break
        await asyncio.sleep(0.05)
    assert not alive(keeper) and not browser_keeper.note_file(tmp_path).exists()


async def test_without_a_keeper_the_server_is_the_engines_own_child_as_before(tmp_path, monkeypatch):
    async def broken(*a, **k):
        raise RuntimeError("no keeper here")
    monkeypatch.setattr(browser_keeper, "connect", broken)
    server = engine(tmp_path, tmp_path / "starts")
    try:
        reply = await asyncio.wait_for(server.handle(call(1)), 20)
        assert "server" in reply["result"]["content"][0]["text"] and hasattr(server.proc, "pid")
    finally:
        server.proc.kill()
        await server.proc.wait()


def test_the_keeper_is_known_by_its_server_and_options_not_by_the_engine(tmp_path):
    pkg = tmp_path / "chrome-devtools-mcp"
    script = pkg / "build" / "src" / "bin" / "chrome-devtools-mcp.js"
    script.parent.mkdir(parents=True)
    script.write_text("")
    (pkg / "package.json").write_text(json.dumps({"version": "1.10.1"}))
    argv = ["node", str(script), "--autoConnect"]
    same = browser_keeper.identity(argv, {"A": "1"})
    assert browser_keeper.identity(argv, {"A": "1"}) == same
    assert browser_keeper.identity([*argv, "--x"], {"A": "1"}) != same
    (pkg / "package.json").write_text(json.dumps({"version": "1.11.0"}))
    assert browser_keeper.identity(argv, {"A": "1"}) != same  # a new server version is a new keeper
    assert len(browser_keeper.socket_path(tmp_path / ("x" * 200)).encode()) < 104
    assert browser_keeper.socket_path(Path("/Users/someone/.ken")) == "/Users/someone/.ken/browser-keeper.sock"
