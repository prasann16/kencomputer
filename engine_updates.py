"""The Mac app's engine keeps itself current between app releases: Ken's own code and pages come as a small signed
package, fetched here and run by the app's launcher (launch.py) at the next quiet moment. Everything about trust is
the launcher's: this only downloads, unpacks and asks. What it brings is checked there again at every start, and an
update that doesn't work is dropped there by itself. From source, and in an app from before the launcher, it's off.

A beta app takes the beta updates (every change that reaches main and passes its tests); a released app takes only
the ones promoted to stable."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import Callable

log = logging.getLogger("ken")

FEED = os.environ.get("KEN_ENGINE_FEED") or "https://github.com/prasann16/kencomputer/releases/download/engine-{channel}/"
EVERY = 3600  # seconds between looks
FIRST_LOOK = 300  # after the engine starts
MAX_BYTES = 60 * 1024 * 1024  # a package is a few MB; anything like this isn't one


def launcher():
    """launch.py, if this engine was started by it (the Mac app with engine updates); else None."""
    if "KEN_ENGINE_SRC" not in os.environ:
        return None
    try:
        import launch
        return launch if launch.TRUSTED_KEYS else None
    except ImportError:
        return None


def channel() -> str:
    return "beta" if "-beta." in os.environ.get("KEN_APP_VERSION", "") else "stable"


def running(launch) -> dict:
    """The engine that's running: {"serial", "update": bool, "notes"}."""
    folder = os.environ.get("KEN_ENGINE_SRC", "")
    if folder:
        try:
            manifest = json.loads((Path(folder) / launch.MANIFEST).read_text())
            return {"serial": manifest["serial"], "update": True, "notes": manifest.get("notes") or []}
        except (OSError, ValueError, KeyError):
            pass
    return {"serial": launch.bundled().get("serial"), "update": False, "notes": []}


def _get(url: str, limit: int) -> bytes:
    if not url.startswith("https://"):
        raise ValueError("updates only come over https")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Ken"}), timeout=60) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("too big to be an engine update")
    return data


def wanted(pointer: dict, home: Path, launch, now: dict) -> bool:
    """Whether the newest published update is one to fetch: newer than what's running, made for this app's
    libraries, and not one that already failed here or that they went back from."""
    state = launch.load_state(home)
    serial = pointer.get("serial")
    return (isinstance(serial, int) and isinstance(now.get("serial"), int) and serial > now["serial"]
            and serial > (launch.bundled().get("serial") or 0)
            and pointer.get("fingerprint") == launch.bundled().get("fingerprint")
            and serial not in state.get("bad", []) and serial != state.get("held_back") and serial != state.get("active"))


def install(package: bytes, pointer: dict, home: Path, launch) -> int:
    """Unpack a downloaded package where the launcher looks, and make it the next engine. The launcher's own check
    decides whether it's Ken's (signed, every file as signed); one that isn't never gets a folder. Its serial."""
    if hashlib.sha256(package).hexdigest() != pointer.get("sha256"):
        raise ValueError("the download doesn't match what was published")
    versions = launch.versions_dir(home)
    versions.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=versions, prefix=".new-") as tmp:
        folder = Path(tmp) / "update"
        folder.mkdir()
        archive = Path(tmp) / "package.tar.gz"
        archive.write_bytes(package)
        with tarfile.open(archive) as tar:
            tar.extractall(folder, filter="data")  # nothing outside the folder, no links out of it, no devices
        manifest = launch.verify(folder)
        serial = manifest["serial"]
        if serial != pointer.get("serial"):
            raise ValueError("it isn't the version that was published")
        final = versions / str(serial)
        if final.exists():
            _remove(final)
        # Read-only, so nothing (Finder's .DS_Store, a tool run in the folder) adds a file to it: one extra file and
        # the launcher wouldn't run it again.
        folder.rename(final)
        for path in [*final.rglob("*"), final]:
            path.chmod(0o555 if path.is_dir() else 0o444)
    launch.activate(home, serial)
    return serial


def _remove(folder: Path) -> None:
    for path in [folder, *folder.rglob("*")]:
        if path.is_dir() and not path.is_symlink():
            path.chmod(0o755)
    shutil.rmtree(folder, ignore_errors=True)


def tidy(home: Path, launch) -> None:
    """Keep the update that runs and the one to go back to; older ones go."""
    state = launch.load_state(home)
    keep = {str(state.get(k)) for k in ("active", "previous", "held_back") if isinstance(state.get(k), int)}
    current = Path(os.environ.get("KEN_ENGINE_SRC") or "/nonexistent").name
    for folder in launch.versions_dir(home).glob("*"):
        if folder.name not in keep and folder.name != current and folder.is_dir():
            _remove(folder)


def look(home: Path, launch) -> int | None:
    """One look for something newer: fetched, unpacked and set to run next if there is. Its serial, else None."""
    base = FEED.format(channel=channel())
    pointer = json.loads(_get(base + f"{channel()}.json", 1024 * 1024))
    if not wanted(pointer, home, launch, running(launch)):
        return None
    name = str(pointer.get("file", ""))
    if "/" in name or not name.endswith(".tar.gz"):
        raise ValueError("the published update names an odd file")
    serial = install(_get(base + name, MAX_BYTES), pointer, home, launch)
    tidy(home, launch)
    return serial


def status(home: Path) -> dict | None:
    """For Settings: what's running and whether there's a version to go back to. None where there are no updates."""
    launch = launcher()
    if launch is None:
        return None
    state, now = launch.load_state(home), running(launch)
    active = state.get("active")  # set to run next, when it isn't what's running now: it starts at a quiet moment
    waiting = active if isinstance(active, int) and active != now["serial"] and active not in state.get("bad", []) else None
    return {"serial": now["serial"], "update": now["update"], "notes": now["notes"], "channel": channel(),
            "can_go_back": now["update"], "waiting": waiting}


RESTART = False  # they went back a version: start that one at the next quiet moment


def go_back(home: Path) -> dict | None:
    """Settings → go back to the version before. Starts at the next quiet moment (watch)."""
    global RESTART
    launch = launcher()
    if launch is None or not running(launch)["update"]:
        return None
    launch.go_back(home)
    RESTART = True
    return status(home)


async def watch(home: Path, busy: Callable[[], bool], restart: Callable[[], None]) -> None:
    """Look now and then; when something new is in place (or they asked to go back), restart at a quiet moment so the
    launcher starts it. Never in the middle of a chat or a job."""
    launch = launcher()
    if launch is None or os.environ.get("KEN_NO_AUTOUPDATE"):
        return
    pending, first = False, True
    while True:
        try:
            if first:  # settle after starting, but a restart they asked for (going back) doesn't wait for it
                for _ in range(FIRST_LOOK // 5):
                    if RESTART and not busy():
                        break
                    await asyncio.sleep(5)
                first = False
            serial = None if RESTART else await asyncio.to_thread(look, home, launch)
            if serial:
                log.info("engine update %s is in place; starting it when Ken is quiet", serial)
                pending = True
        except Exception as e:
            log.warning("engine update check failed: %r", e)
        waited = 0
        while waited < EVERY:
            if (pending or RESTART) and not busy():
                log.info("restarting into %s", "the version before" if RESTART else "the engine update")
                restart()
                return
            await asyncio.sleep(20)
            waited += 20
