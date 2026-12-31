"""Keeps Ken's one connection to their Chrome in a small process of its own, so it outlives the engine.

Chrome shows "Allow remote debugging?" for every new connection to it, even while an allowed one is open
(checked on Chrome 159). The browser server (chrome-devtools-mcp) holds that connection, so each time it starts
they are asked again. As the engine's child it started with every engine start: every update, every restart.
Here it is the child of a keeper that stays up across those, so they are asked once per Chrome start.

The keeper only passes lines between the engine and the server. Google's server ships a daemon of its own
(build/src/daemon), not used here: it cuts every call at 60 seconds, the time someone may need to click Allow,
and it can't list the tools.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

LINE = 64 * 1024 * 1024  # a screenshot comes back as one line
ALONE = 12 * 60 * 60  # with no engine for this long (Ken quit for good, or removed), the keeper stops
STOP = b'{"keeper":"stop"}\n'  # from an engine that needs a different server: not passed on


def note_file(home: Path) -> Path:
    return Path(home) / "browser-keeper.json"


def socket_path(home: Path) -> str:
    """In the Ken home, where nothing tidies it away while the keeper runs (a Mac clears unused files out of its
    temp folder after a few days). A socket's path is capped near 104 bytes: a long home gets one in the temp folder."""
    path = str(Path(home) / "browser-keeper.sock")
    if len(path.encode()) < 100:
        return path
    name = f"ken-browser-{hashlib.sha256(str(home).encode()).hexdigest()[:10]}.sock"
    path = os.path.join(tempfile.gettempdir(), name)
    return path if len(path.encode()) < 100 else os.path.join("/tmp", name)


def identity(argv: list, env: dict) -> str:
    """What makes a running keeper the right one: the same server, options and version. Not the engine's version:
    an engine update must find its keeper again."""
    version = ""
    for arg in argv:
        for folder in list(Path(arg).parents)[:5] if str(arg).endswith(".js") else []:
            try:
                version = version or str(json.loads((folder / "package.json").read_text()).get("version", ""))
            except (OSError, ValueError):
                pass
    return hashlib.sha256(json.dumps([1, argv, sorted(env.items()), version]).encode()).hexdigest()[:16]


def _note(home: Path) -> dict:
    try:
        note = json.loads(note_file(home).read_text())
        return note if isinstance(note, dict) else {}
    except (OSError, ValueError):
        return {}


def _command() -> list:
    return [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, str(Path(__file__).with_name("bot.py"))]


async def connect(home: Path, argv: list, env: dict, start: bool = True):
    """The keeper's two streams: the running one when it is the right server, else a new one (the old one told
    to stop). None when there is none and `start` is off."""
    want, note = identity(argv, env), _note(home)
    if note.get("socket"):
        try:
            reader, writer = await asyncio.open_unix_connection(note["socket"], limit=LINE)
            if note.get("id") == want:
                return reader, writer
            writer.write(STOP)
            await writer.drain()
            await reader.read()  # it closes when it has stopped
            writer.close()
        except OSError:
            pass  # that keeper is gone
    if not start:
        return None
    path = socket_path(home)
    keeper = subprocess.Popen([*_command(), "--browser-keeper", str(home), path, want, *argv], env={**os.environ, **env},
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              start_new_session=True)  # its own session: stopping the engine doesn't take it along
    threading.Thread(target=keeper.wait, daemon=True).start()  # should it stop first, it isn't left as a zombie
    for _ in range(200):
        if _note(home).get("id") == want:
            try:
                return await asyncio.open_unix_connection(path, limit=LINE)
            except OSError:
                pass
        await asyncio.sleep(0.05)
    raise RuntimeError("The browser keeper didn't start.")


async def keep(home: Path, path: str, ident: str, argv: list, alone: float = ALONE) -> None:
    server = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                  stderr=asyncio.subprocess.DEVNULL, limit=LINE)
    engine = None  # the one engine connected now
    left = time.monotonic()
    done = asyncio.Event()

    async def to_engine() -> None:
        while line := await server.stdout.readline():
            if engine is not None:
                try:
                    engine.write(line)
                    await engine.drain()
                except OSError:
                    pass
        done.set()

    async def from_engine(reader, writer) -> None:
        nonlocal engine, left
        old, engine = engine, writer  # a new engine takes over: the old one has stopped or is stopping
        if old is not None:
            old.close()
        try:
            while line := await reader.readline():
                if line == STOP:
                    done.set()
                    return
                server.stdin.write(line)
                await server.stdin.drain()
        except (OSError, ValueError):
            pass
        finally:
            if engine is writer and not done.is_set():
                engine, left = None, time.monotonic()
                writer.close()

    async def nobody() -> None:
        while engine is not None or time.monotonic() - left < alone:
            await asyncio.sleep(min(30, alone))
        done.set()

    try:
        os.unlink(path)
    except OSError:
        pass
    old_mask = os.umask(0o177)  # only this user may talk to it
    try:
        listener = await asyncio.start_unix_server(from_engine, path=path, limit=LINE)
    finally:
        os.umask(old_mask)
    note = note_file(home)
    note.write_text(json.dumps({"pid": os.getpid(), "socket": path, "id": ident}))
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, done.set)
    tasks = [asyncio.create_task(to_engine()), asyncio.create_task(nobody())]
    await done.wait()
    for task in tasks:
        task.cancel()
    if _note(home).get("pid") == os.getpid():
        note.unlink(missing_ok=True)
    listener.close()
    try:
        os.unlink(path)
    except OSError:
        pass
    if server.returncode is None:
        server.terminate()
        try:
            await asyncio.wait_for(server.wait(), 5)
        except asyncio.TimeoutError:
            server.kill()
            await server.wait()
    if engine is not None:
        engine.close()  # acknowledge STOP only once the old server has exited


def main() -> None:
    home, path, ident, *argv = sys.argv[sys.argv.index("--browser-keeper") + 1:]
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    asyncio.run(keep(Path(home), path, ident, argv, float(os.environ.get("KEN_BROWSER_KEEP_SECONDS") or ALONE)))
