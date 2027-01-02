"""Where Claude Code and Codex come from.

Terminal installs get both from pip. The Mac app leaves them out (they'd make it ~550 MB bigger, and
most people use only one): it uses the copy already on this computer when that's new enough, or
downloads one, the first time it's needed.

Which version: the one Ken was built with, or a newer one named for this computer's track (beta or stable, the
same two as engine updates) in runtimes.json on that track's release. desktop/runtime_pins.py puts it there once
a day, after the newest release of each on PyPI has started and answered through Ken's own integration. So a new
Claude Code or Codex needs no new app. A new one is tried here the same way before it is used (check), and the
one that worked stays in use, and on disk, until it has passed.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import logging
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

# Written by desktop/build_engine.py: for each runtime, the pip wheel Ken was built with.
PINS = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "runtimes.json"
# The newer ones come from PyPI too, and from nowhere else: the file every pip install of them gets.
PYPI = "https://files.pythonhosted.org/packages/"
WHEELS = {"claude": "claude_agent_sdk-", "codex": "openai_codex_cli_bin-"}
NAMED = "pins.json"  # in the runtimes folder: what this computer's track named at the last look
EVERY = 86400  # seconds between looks
# Inside each wheel: the program, and for Codex the helper folder it wants on PATH.
INSIDE = {"claude": ("claude_agent_sdk/_bundled/claude", None),
          "codex": ("codex_cli_bin/bin/codex", "codex_cli_bin/codex-path")}
# Where a copy on this computer may live (the app's own PATH is short).
PLACES = ["/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin", "~/.claude/local", "~/.npm-global/bin",
          "~/.bun/bin", "/Applications/Codex.app/Contents/Resources"]

_chosen: dict[str, str] = {}
_locks: dict[str, asyncio.Lock] = {}
_state: dict[str, dict] = {}  # while getting one: {"progress": 0.4}; after it failed: {"error": "…"}
_behind: set[str] = set()  # in use, but not the version wanted now: the newer one is tried in the background


def _read(path: Path) -> dict:
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _named(name: str, built: dict) -> dict | None:
    """The version this computer's track names for `name`, when it is one to use: for this kind of Mac, a wheel
    of that program on PyPI, and no older than the one this Ken was built with."""
    try:
        pin = _read(_folder() / NAMED)[name]
        wheel = pin["wheels"][platform.machine()]
        url, digest = wheel["url"], wheel["sha256"]
        if not (url.startswith(PYPI) and url.rpartition("/")[2].startswith(WHEELS[name]) and len(digest) == 64):
            return None
        if _version(pin["version"]) < _version(built["version"]) or not _version(pin["runs"]):
            return None
        return {"version": pin["version"], "runs": pin["runs"], "url": url, "sha256": digest}
    except (KeyError, TypeError, AttributeError):
        return None


def _pins() -> dict:
    built = _read(PINS)
    return {name: _named(name, pin) or pin for name, pin in built.items()}


def _folder() -> Path:
    return Path(os.environ.get("KEN_HOME", str(Path.home() / ".ken"))) / "runtimes"


def _pip_has(name: str) -> bool:
    """The pip install (terminal Ken) ships the runtime: nothing to do."""
    module = {"claude": "claude_agent_sdk", "codex": "codex_cli_bin"}[name]
    try:
        spec = importlib.util.find_spec(module)
    except (ImportError, ValueError):
        return False
    if spec is None or not spec.origin:
        return False
    return (Path(spec.origin).parent.parent / INSIDE[name][0]).is_file()


def _use(name: str, program: str) -> None:
    _chosen[name] = program
    folders = [str(Path(program).parent)]
    helper = INSIDE[name][1]
    if helper and (Path(program).parents[2] / helper).is_dir():  # a downloaded Codex's ripgrep
        folders.append(str(Path(program).parents[2] / helper))
    path = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p and p not in folders]
    os.environ["PATH"] = os.pathsep.join(folders + path)  # the Claude SDK finds `claude` on PATH


def _version(text: str) -> tuple:
    for word in text.split():
        parts = word.strip("v").split(".")
        if len(parts) >= 2 and all(p.isdigit() for p in parts):
            return tuple(int(p) for p in parts)
    return ()


def _good_enough(name: str, found: tuple, pinned: tuple) -> bool:
    # Claude Code stays compatible going forward; Codex's app-server changes with each minor version.
    return found >= pinned if name == "claude" else found[:2] == pinned[:2]


def _runs(pin: dict) -> str:
    """The program's own version (Claude Code 2.1.300), not its pip package's (claude-agent-sdk 0.2.167)."""
    return pin.get("runs") or pin["version"]


def _on_this_computer(name: str, version: str) -> str | None:
    """The newest copy on this computer, if it's new enough (a Mac can have an old one lying around)."""
    seen, best = set(), (None, ())
    for folder in os.environ.get("PATH", "").split(os.pathsep) + PLACES:
        program = Path(folder).expanduser() / name
        if not folder or program in seen or not program.is_file() or not os.access(program, os.X_OK):
            continue
        if _folder() in program.parents:  # Ken's own download, on PATH since it was chosen: not a copy of theirs
            continue
        seen.add(program)
        try:
            out = subprocess.run([str(program), "--version"], capture_output=True, text=True, timeout=15).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        found = _version(out)
        if _good_enough(name, found, _version(version)) and found > best[1]:
            best = (str(program), found)
    return best[0]


def _download(name: str, pin: dict, show: bool = True) -> str:
    folder = _folder() / f"{name}-{pin['version']}"
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        wheel, digest = Path(tmp) / "wheel.zip", hashlib.sha256()
        try:  # the app's own Python may not find the Mac's certificates
            import certifi, ssl
            context = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            context = None
        with urllib.request.urlopen(pin["url"], timeout=60, context=context) as r, open(wheel, "wb") as f:
            size, got = int(r.headers.get("Content-Length") or 0), 0
            while chunk := r.read(1 << 20):
                digest.update(chunk)
                f.write(chunk)
                got += len(chunk)
                if show:
                    _state[name] = {"progress": round(min(0.99, got / size), 2) if size else None}
        if digest.hexdigest() != pin["sha256"]:
            raise RuntimeError("The download was damaged. Try again.")
        out = Path(tmp) / "out"
        keep = Path(INSIDE[name][0]).parts[0] + "/"  # the whole package: Codex has helpers next to it
        with zipfile.ZipFile(wheel) as z:
            names = [n for n in z.namelist() if n.startswith(keep)]
            z.extractall(out, names)
        for n in names:  # zip doesn't keep the "can run" flag
            if not n.endswith("/"):
                (out / n).chmod(0o755)
        shutil.rmtree(folder, ignore_errors=True)
        out.rename(folder)
    return str(folder / INSIDE[name][0])  # the one from before stays until the next start: something may be running it


def _failed(name: str) -> str:
    """The version that was tried on this computer and didn't work: not tried again."""
    try:
        return (_folder() / f"{name}.failed").read_text().strip()
    except OSError:
        return ""


async def check(name: str, program: str) -> None:
    """Start `program` and ask it what it offers, the way Ken talks to it, signed out and in a folder of its own.
    Raises when it doesn't start or doesn't answer: a release that broke, or one Ken's integration can't talk to."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        if name == "claude":
            from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

            async def ask():
                options = ClaudeAgentOptions(cli_path=program, setting_sources=[], strict_mcp_config=True,
                                             env={"CLAUDE_CONFIG_DIR": home})
                async with ClaudeSDKClient(options=options) as client:
                    return (await client.get_server_info() or {}).get("models")
        else:
            from openai_codex import AsyncCodex, CodexConfig

            async def ask():
                config = CodexConfig(codex_bin=program, env={"CODEX_HOME": home}, client_name="ken", client_title="Ken Computer")
                async with AsyncCodex(config) as client:
                    return (await client.models()).data
        if not await asyncio.wait_for(ask(), 60):
            raise RuntimeError("it started but listed no models")


def setup() -> None:
    """At start: use what an earlier start chose or downloaded (no slow checks). When that isn't the version wanted
    now, the one that worked before stays in use until the new one has passed its check (update). Never one older
    than this Ken was built with."""
    built, pins = _read(PINS), _pins()
    _behind.clear()
    for name, pin in pins.items():
        if _pip_has(name):
            continue
        floor, wanted, failed = built[name], _folder() / f"{name}-{pin['version']}", _failed(name) == pin["version"]
        try:  # a copy on this computer, and the version it was checked against
            remembered, checked = ((_folder() / f"{name}.path").read_text().split("\n") + [""])[:2]
        except OSError:
            remembered, checked = "", ""
        older = sorted((_version(f.name.rpartition("-")[2]), f) for f in _folder().glob(f"{name}-*") if f.is_dir() and f != wanted)
        now = ([remembered] if checked == _runs(pin) else []) + ([] if failed else [str(wanted / INSIDE[name][0])])
        before = ([remembered] if _version(checked) >= _version(_runs(floor)) else []) + [
            str(f / INSIDE[name][0]) for version, f in reversed(older) if version >= _version(floor["version"])]
        for program in now + before:
            if program and Path(program).is_file():
                _use(name, program)
                if program not in now and not failed:
                    _behind.add(name)
                break
        for _, old in older:  # downloads nothing uses any more
            if not _chosen.get(name, "").startswith(str(old) + os.sep):
                shutil.rmtree(old, ignore_errors=True)


def codex_bin() -> str | None:
    """The Codex for CodexConfig.codex_bin, or None for pip's own."""
    return os.environ.get("CODEX_BIN") or _chosen.get("codex")


async def ensure(name: str) -> None:
    """Make sure `name` can run: a good copy on this computer, else a one-time download. Raises if it can't."""
    if not missing(name):
        return
    pin = _pins()[name]
    async with _locks.setdefault(name, asyncio.Lock()):
        if not missing(name):
            return
        _state[name] = {"progress": 0}
        try:
            program = await asyncio.to_thread(_on_this_computer, name, _runs(pin))
            if program:
                _folder().mkdir(parents=True, exist_ok=True)
                (_folder() / f"{name}.path").write_text(f"{program}\n{_runs(pin)}")
            else:
                program = await asyncio.to_thread(_download, name, pin)
        except Exception as exc:
            label = {"claude": "Claude", "codex": "Codex"}[name]
            _state[name] = {"error": f"Couldn’t download {label}. Check the internet and try again."}
            logging.getLogger(__name__).warning("getting %s failed: %s", name, exc)
            raise RuntimeError(_state[name]["error"]) from exc
        _state.pop(name, None)
        _behind.discard(name)
        _use(name, program)


async def _advance(name: str) -> None:
    """Move to the version wanted now, in the background. The one in use stays until the new one has started and
    answered here; one that doesn't is dropped and not tried again, and Ken carries on with the one that works."""
    pin = _pins()[name]
    async with _locks.setdefault(name, asyncio.Lock()):
        if name not in _behind:
            return
        log, why = logging.getLogger(__name__), None
        for get in (lambda: _on_this_computer(name, _runs(pin)), lambda: _download(name, pin, show=False)):
            try:
                program = await asyncio.to_thread(get)
            except Exception as exc:  # no internet, say: it is tried again at the next look
                log.warning("getting %s %s failed: %s", name, pin["version"], exc)
                return
            if not program:
                continue
            try:
                await check(name, program)
            except Exception as exc:
                why = exc
                continue
            if not program.startswith(str(_folder()) + os.sep):
                (_folder() / f"{name}.path").write_text(f"{program}\n{_runs(pin)}")
            _behind.discard(name)
            _use(name, program)
            log.info("%s is now %s (%s)", name, _runs(pin), program)
            return
        log.warning("%s %s didn't work on this computer (%r); staying with %s", name, pin["version"], why, _chosen.get(name))
        shutil.rmtree(_folder() / f"{name}-{pin['version']}", ignore_errors=True)
        (_folder() / f"{name}.failed").write_text(pin["version"])
        _behind.discard(name)


def status() -> dict:
    """The ones being downloaded ({"progress"}) or that failed ({"error"}), for the app."""
    return {name: dict(s) for name, s in _state.items()}


def get_ready(name: str) -> None:
    """Start getting `name` in the background, for the app's Try again and for a start that needs it."""
    if missing(name) and "progress" not in _state.get(name, {}):
        task = asyncio.get_running_loop().create_task(ensure(name))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())  # the failure is in status()
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)


_tasks: set = set()


def missing(name: str) -> bool:
    """`name` would have to be found or downloaded before it can run."""
    return bool(_pins().get(name)) and not _pip_has(name) and not (name in _chosen and Path(_chosen[name]).is_file()) \
        and not (name == "codex" and os.environ.get("CODEX_BIN"))


async def update(signed_in=()) -> None:
    """At start, get what's needed in the background before the first message: the ones this computer
    has used (after a Ken update to newer ones) and the accounts signed in (after the update that took
    them out of the app). And move the ones in use to the version wanted now."""
    for name in _pins():
        used = any(_folder().glob(f"{name}-*")) or (_folder() / f"{name}.path").exists()
        if (used or name in signed_in) and missing(name):
            try:
                await ensure(name)
            except Exception:
                pass  # tried again when it's needed
        elif name in _behind:
            await _advance(name)


def look() -> bool:
    """Ask which versions this computer's track names now (runtimes.json beside its engine updates). True when
    that changed. A track that names none yet means the ones Ken was built with."""
    import engine_updates

    home, saved = _folder().parent, _folder() / NAMED
    url = engine_updates.FEED.format(channel=engine_updates.track(home)) + f"runtimes.json?at={int(time.time())}"
    try:
        data = engine_updates._get(url, 100_000)
        if not isinstance(json.loads(data), dict):
            raise ValueError("not a list of versions")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        data = b""
    try:
        had = saved.read_bytes()
    except OSError:
        had = b""
    if data == had:
        return False
    saved.parent.mkdir(parents=True, exist_ok=True)
    tmp = saved.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(saved)
    return True


async def watch(signed_in=()) -> None:
    """For as long as Ken runs: at start and then once a day, look for newer versions, get what's needed and move
    to what's wanted."""
    follows = bool(_read(PINS)) and not os.environ.get("KEN_NO_AUTOUPDATE")  # else pip brought them, with Ken's own updates
    while True:
        try:
            if follows and await asyncio.to_thread(look):
                using = dict(_chosen)
                setup()
                for name, program in using.items():
                    if name not in _chosen:
                        _use(name, program)
        except Exception as exc:
            logging.getLogger(__name__).warning("looking for newer Claude Code and Codex failed: %r", exc)
        await update(signed_in)
        if not follows:
            return
        await asyncio.sleep(EVERY)
