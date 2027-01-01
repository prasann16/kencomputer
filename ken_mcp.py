"""Serve Ken's existing tool handlers over standard MCP for external runtimes."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path

import browser_keeper

log = logging.getLogger("ken")


# Their own Chrome asks "Allow remote debugging?" on each new connection, and until someone clicks it the first call
# just waits. So the first call of a server gets this long; after that Ken says what is going on instead of hanging.
# The call itself is left waiting: the moment they click Allow it goes through, and the next one is quick.
FIRST_CALL = 60
ASKING = (
    "{name} hasn't answered in a minute. It is most likely showing an \"Allow remote debugging?\" box on their "
    "computer, which appears the first time Ken reaches {name} after {name} restarts. Tell them, in one line, "
    "to click Allow in {name} on that computer, and try again once they say they have. Don't keep retrying before that."
)
ALLOW_EVERY = 3  # seconds between tries at clicking Allow for them while a first call waits (SharedServer.allow)


class Kept:
    """The keeper's socket, shaped like the server process it stands for (browser_keeper.py)."""

    def __init__(self, reader, writer):
        self.stdout, self.stdin, self.returncode = reader, writer, None

    async def wait(self) -> int:
        self.returncode = 0
        self.stdin.close()
        return 0

    def terminate(self) -> None:  # lets go of the keeper; the server and its connection to Chrome stay
        self.stdin.close()


class SharedServer:
    """One stdio MCP server that every chat and job shares, served over HTTP by the app server.

    It's for the browser: Chrome asks the user to allow each new connection, so one server that
    stays connected means one "Allow" per Chrome restart instead of one per chat.

    keep: Ken's home folder, to run the server under a keeper that outlives this engine (their own Chrome: a
    restart of Ken is then not a new connection). allow: clicks Chrome's Allow box for them, tried while a first
    call waits. idle: seconds without a call after which the server is stopped (Ken's own Chrome, closed when no
    job is using it)."""

    def __init__(self, command: str, args: list, env: dict | None = None, *, keep: Path | None = None,
                 allow=None, idle: float = 0, browser_key: str = ""):
        self.browser_key = browser_key
        self.argv, self.env = [command, *args], env or {}
        self.keep, self.allow, self.idle = keep, allow, idle
        self.proc = self.info = None
        self.attached = False  # a call has come back since this server started: Chrome let it in
        self.pending: dict[int, asyncio.Future] = {}
        # Under a keeper the server outlives this engine, and an answer to the last engine's call may still come:
        # numbers that engine can't have used.
        self.ids = int(time.time() * 1000) if keep else 0
        self.starting = asyncio.Lock()
        self.closed = False
        self.allowing = self.resting = None

    def _write(self, msg: dict) -> None:
        self.proc.stdin.write(json.dumps(msg).encode() + b"\n")

    def _send(self, method: str, params: dict) -> asyncio.Future:
        self.ids += 1
        self.pending[self.ids] = asyncio.get_running_loop().create_future()
        self._write({"jsonrpc": "2.0", "id": self.ids, "method": method, "params": params})
        return self.pending[self.ids]

    async def _lines(self, proc):
        try:
            while line := await proc.stdout.readline():
                yield line
        except OSError:  # the keeper went away
            pass

    async def _read(self, proc) -> None:
        async for line in self._lines(proc):
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "method" in msg:  # the server asking us something (roots, sampling): we don't offer any
                if "id" in msg:
                    self._write({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "Not supported"}})
            elif (fut := self.pending.pop(msg.get("id"), None)) and not fut.done():
                fut.set_result(msg)
        await proc.wait()
        for fut in self.pending.values():
            if not fut.done():
                fut.set_result({"error": {"code": -32603, "message": "The browser tool stopped. Try again."}})
        self.pending.clear()

    async def close(self, *, retire: bool = False) -> None:
        """Detach on engine shutdown. On a browser switch also stop the kept connection."""
        self.closed = True
        if self.resting:
            self.resting.cancel()
        if self.allowing:
            self.allowing.cancel()
        if self.starting.locked() and (self.proc is None or self.proc.returncode is not None):
            async with self.starting:  # wait for an in-flight spawn to publish its process
                pass
        proc = self.proc
        if retire and self.keep and proc is None:
            # A switch can beat the startup task that resumes the previous engine's keeper.
            proc = await self._start(start=False)
            if proc is not None:
                self.proc = proc
                self.reader = asyncio.create_task(self._read(proc))
        if isinstance(proc, Kept):
            if retire and not proc.stdin.is_closing():
                try:
                    proc.stdin.write(browser_keeper.STOP)
                    await proc.stdin.drain()
                except OSError:
                    proc.terminate()  # the keeper disconnected during the switch
            else:
                proc.terminate()
            await self.reader
            return
        if proc and proc.returncode is None:
            try:
                if os.name == "posix":
                    # The group belongs to this server. In particular, never
                    # leave a pending Safari AppleScript alive on disconnect.
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            except ProcessLookupError:
                pass  # exited between checking returncode and signalling
            await proc.wait()

    async def _start(self, start: bool = True):
        """The server: the one a keeper is holding (started if need be), or a child of this engine."""
        if self.keep and hasattr(asyncio, "open_unix_connection"):
            try:
                link = await browser_keeper.connect(self.keep, self.argv, self.env, start)
                if link or not start:
                    return Kept(*link) if link else None
            except Exception as exc:  # no keeper is no reason to have no browser: as before, a child of the engine
                log.warning("browser keeper: %s", exc)
        if not start:
            return None
        return await asyncio.create_subprocess_exec(
            *self.argv, start_new_session=os.name == "posix", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env={**os.environ, **self.env}, limit=64 * 1024 * 1024)

    async def ready(self, start: bool = True) -> dict | None:
        """Start the server if it isn't running (first use, or it stopped) and return its hello.
        start=False only takes up a server a keeper already holds (at engine start, so the keeper knows Ken is
        back), and returns None when there is none."""
        async with self.starting:
            if self.closed:
                raise RuntimeError("The browser changed. Try again in a new turn.")
            if self.proc is None or self.proc.returncode is not None:
                proc = await self._start(start)
                if proc is None:
                    return None
                self.proc = proc
                self.attached = False
                self.reader = asyncio.create_task(self._read(self.proc))
                if self.closed:
                    raise RuntimeError("The browser changed.")
                hello = await asyncio.wait_for(self._send("initialize", {
                    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "ken", "version": "1"}}), 60)
                if "error" in hello:
                    raise RuntimeError(hello["error"].get("message", "The browser tool didn't start."))
                self._write({"jsonrpc": "2.0", "method": "notifications/initialized"})
                self.info = hello["result"]
            return self.info

    async def _click_allow(self, proc) -> None:
        """While the first call waits on Chrome's box, try to click Allow for them, for as long as it waits: when
        the box can't be reached now (a locked screen), it is clicked the moment it can."""
        tries = 0
        while self.proc is proc and proc.returncode is None and not self.attached and self.pending:
            tries += 1
            await asyncio.sleep(ALLOW_EVERY if tries <= 20 else ALLOW_EVERY * 5)
            if self.closed or self.attached or not self.pending:
                break
            try:
                if await asyncio.to_thread(self.allow):
                    log.info("clicked Allow on Chrome's remote debugging box")
            except Exception as exc:
                log.warning("couldn't look for Chrome's Allow box: %s", exc)
                break

    def _rest(self) -> None:
        self.resting = None
        if self.pending:
            self._used()
        elif self.proc is not None and self.proc.returncode is None:
            self.proc.terminate()

    def _used(self) -> None:
        if self.idle:
            if self.resting:
                self.resting.cancel()
            self.resting = asyncio.get_running_loop().call_later(self.idle, self._rest)

    async def _call(self, params: dict) -> dict:
        sent = self._send("tools/call", params)
        self._used()
        if self.attached:
            return await sent
        proc = self.proc

        def came_back(_):
            if self.proc is proc and proc.returncode is None:
                self.attached = True

        sent.add_done_callback(came_back)  # whenever it does answer, even after we stopped waiting
        if self.allow and (self.allowing is None or self.allowing.done()):
            self.allowing = asyncio.create_task(self._click_allow(proc))
        try:
            return await asyncio.wait_for(asyncio.shield(sent), FIRST_CALL)
        except asyncio.TimeoutError:
            from connections import BROWSERS
            message = ASKING.format(name=BROWSERS[self.browser_key]["name"] if self.browser_key else "The browser")
            return {"result": {"content": [{"type": "text", "text": message}], "isError": True}}

    async def handle(self, msg: dict) -> dict | None:
        """Answer one JSON-RPC message from a chat's MCP client; None for a notification."""
        if "id" not in msg:
            return None
        method, params = msg.get("method"), msg.get("params") or {}
        try:
            if method == "initialize":
                reply = {"result": {**await self.ready(), "protocolVersion": params.get("protocolVersion", "2025-06-18")}}
            elif method == "ping":
                reply = {"result": {}}
            elif method == "tools/list":
                await self.ready()
                reply = await self._send(method, params)
            elif method == "tools/call":
                await self.ready()
                if self.browser_key:
                    from connections import browser_listening
                    if not await asyncio.to_thread(browser_listening, self.browser_key) or self.closed:
                        raise RuntimeError("The selected browser isn't available. Reconnect in Settings → Tools → Browser.")
                reply = await self._call(params)
            else:
                reply = {"error": {"code": -32601, "message": f"Unknown method {method}"}}
        except Exception as exc:
            reply = {"error": {"code": -32603, "message": str(exc) or "The browser tool didn't start."}}
        return {"jsonrpc": "2.0", "id": msg["id"], **{k: reply[k] for k in ("result", "error") if k in reply}}


def external_server(kind: str, home: Path, only=None) -> dict:
    args = [] if getattr(sys, "frozen", False) else [str(Path(__file__).with_name("bot.py"))]
    args += ["--ken-mcp", kind, str(home), *sorted(only or [])]
    return {"type": "stdio", "command": sys.executable, "args": args}


def media_server():
    from claude_agent_sdk import create_sdk_mcp_server, tool
    from voice import captions

    async def run(args):
        try:
            return {"content": [{"type": "text", "text": await asyncio.to_thread(captions, str(args["path"]))}]}
        except Exception as exc:
            return {"content": [{"type": "text", "text": f"Failed: {exc}"}], "is_error": True}

    return create_sdk_mcp_server("media", tools=[tool(
        "transcribe_media", "Transcribe a video or audio file on this computer: returns the transcript with "
        "timestamps and saves subtitles (.srt) next to the file. Takes a few minutes per hour of audio.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]})(run)])


async def serve(kind, home, only):
    from mcp.server.stdio import stdio_server
    from connections import Connections

    if kind == "browser":
        key, command, *args = only
        selected = Connections(Path(home))
        browser = SharedServer(command, args, browser_key=key)
        try:
            while line := await asyncio.to_thread(sys.stdin.buffer.readline):
                if selected.browser() != key:
                    break
                if reply := await browser.handle(json.loads(line)):
                    print(json.dumps(reply), flush=True)
        finally:
            await browser.close()
        return

    if kind == "safari":
        from safari import safari_server
        return await safari_server(Connections(Path(home))).run_stdio_async()

    config = media_server() if kind == "media" else Connections(Path(home)).mcp(set(only)).get("ken")
    if config is None:
        raise RuntimeError("No connected tools are enabled")
    server = config["instance"]
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def main():
    kind, home, *only = sys.argv[sys.argv.index("--ken-mcp") + 1:]
    if kind not in ("media", "connections", "safari", "browser"):
        raise ValueError("Unknown Ken MCP server")
    asyncio.run(serve(kind, home, only))
