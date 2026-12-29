"""The Mac app's engine starts here (desktop/build_engine.py bundles this file, not bot.py, as the program).

Ken's engine and its pages can be newer than the app they came in: an update is a signed folder of their source in
<Ken home>/engine/versions/<serial>/, and this picks which one runs, the newest good one or the one the app shipped
with. The app's own libraries (Python, aiohttp, Whisper…) are always the bundled ones, so an update is only a few MB.

This file is the part an update can never change, so everything that decides what is trusted lives here:
- an update runs only if its list of files is signed with one of TRUSTED_KEYS and every file on disk matches that list
  exactly (nothing changed, nothing added: the folder is first on the import path), checked at every start;
- only if it was built for this app's libraries (the same fingerprint) and is newer than what the app shipped with;
- one that doesn't start is dropped by itself: three starts without staying up for PROVEN_AFTER seconds and it is never
  tried again, the one before it (or the app's own) runs instead;
- everything the engine starts as itself (--held, --canvas, the multiprocessing helpers) runs the same version: the
  choice is handed down in KEN_ENGINE_SRC, never made twice.

From source (python bot.py) none of this is used."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

# Ed25519 public keys (hex) an update's file list may be signed with. Empty: no update is ever trusted, and the app
# runs the engine it shipped with. More than one, so a key can be replaced over two app versions. The private half
# signs in the release workflow (the KEN_ENGINE_SIGNING_KEY secret) and is nowhere in this repository.
TRUSTED_KEYS: tuple[str, ...] = (
    "ed81277bd99f71e983d8901e1a7fb502c3f0a2f90708e02dcf22879bb178cdb4",  # 2026-12-27
)

MANIFEST, SIGNATURE = "MANIFEST.json", "MANIFEST.sig"
PROVEN_AFTER = 90  # seconds an update has to stay up before it counts as working
TRIES = 3  # starts an update gets to prove itself
CHECK_TIMEOUT = 120
PIN = "KEN_ENGINE_SRC"  # the folder this engine runs from ("" = the app's own), for everything it starts as itself


def ken_home() -> Path:
    return Path(os.environ.get("KEN_HOME", str(Path.home() / ".ken")))


def versions_dir(home: Path) -> Path:
    return home / "engine" / "versions"


def _state_file(home: Path) -> Path:
    return home / "engine" / "state.json"


def load_state(home: Path) -> dict:
    try:
        state = json.loads(_state_file(home).read_text())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(home: Path, state: dict) -> None:
    path = _state_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(path)


def bundled() -> dict:
    """What the app shipped with: {"serial": …, "fingerprint": …} (build/engine.json, written by build_engine.py)."""
    try:
        return json.loads((Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "engine.json").read_text())
    except (OSError, ValueError):
        return {}


def _signed(manifest: bytes, signature: bytes, keys: tuple[str, ...]) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    for key in keys:
        try:
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(signature, manifest)
            return True
        except (InvalidSignature, ValueError):
            continue
    return False


def read_manifest(folder: Path, keys: tuple[str, ...] | None = None) -> dict:
    """The update's signed file list, or ValueError saying why it isn't to be trusted."""
    keys = TRUSTED_KEYS if keys is None else keys
    try:
        raw, signature = (folder / MANIFEST).read_bytes(), bytes.fromhex((folder / SIGNATURE).read_text().strip())
    except (OSError, ValueError) as e:
        raise ValueError(f"no signed file list: {e}") from None
    if not _signed(raw, signature, keys):
        raise ValueError("its file list isn't signed by Ken")
    manifest = json.loads(raw)
    if not isinstance(manifest.get("serial"), int) or not isinstance(manifest.get("files"), dict):
        raise ValueError("its file list is malformed")
    return manifest


def verify(folder: Path, keys: tuple[str, ...] | None = None) -> dict:
    """The manifest of an update whose every file is exactly what was signed; ValueError otherwise. Anything that
    isn't in the list is removed before it can matter (a planted json.py or a .pyc would be imported ahead of the
    real one; Finder's .DS_Store is only in the way): what runs is what was signed, and nothing else."""
    manifest = read_manifest(folder, keys)
    expected = {str(name): digest for name, digest in manifest["files"].items()}
    found = set()
    for path in sorted(folder.rglob("*")):
        name = path.relative_to(folder).as_posix()
        if path.is_symlink() or (not path.is_dir() and name not in expected and name not in (MANIFEST, SIGNATURE)):
            try:
                path.unlink()
            except OSError:
                raise ValueError(f"{name} isn't part of this update and couldn't be removed") from None
            continue
        if path.is_dir() or name in (MANIFEST, SIGNATURE):
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected[name]:
            raise ValueError(f"{name} was changed")
        found.add(name)
    missing = set(expected) - found
    if missing:
        raise ValueError(f"{sorted(missing)[0]} is missing")
    if "bot.py" not in expected:
        raise ValueError("it has no engine")
    return manifest


def _compiles(folder: Path, manifest: dict) -> None:
    for name in manifest["files"]:
        if name.endswith(".py"):
            compile((folder / name).read_bytes(), name, "exec")


def check(folder: Path, manifest: dict, program: list[str]) -> None:
    """Try an update before it's ever the running engine: its code compiles, its modules load against this app's
    libraries, and a command goes through it and comes back (what a chat does all day). RuntimeError if not."""
    try:
        _compiles(folder, manifest)
    except SyntaxError as e:
        raise RuntimeError(f"{e.filename} doesn't compile: {e.msg}") from None
    env = {**os.environ, PIN: str(folder)}
    scratch = folder.parent.parent / "check"
    modules = sorted(n[:-3] for n in manifest["files"] if n.endswith(".py") and "/" not in n and n not in ("bot.py", "launch.py", "winrun.py"))
    import base64
    steps = [
        ["-c", "import " + ", ".join(modules)],
        ["--held", str(scratch), "home", "30", base64.b64encode(b"echo ken-ok").decode()],
    ]
    for args in steps:
        try:
            r = subprocess.run([*program, *args], env=env, capture_output=True, text=True, timeout=CHECK_TIMEOUT, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{args[0]} didn't finish") from None
        if r.returncode != 0 or (args[0] == "--held" and "ken-ok" not in r.stdout):
            raise RuntimeError(f"{args[0]} failed: {(r.stderr or r.stdout).strip()[-300:]}")
    import shutil
    shutil.rmtree(scratch, ignore_errors=True)


def choose(home: Path, shipped: dict, keys: tuple[str, ...] | None = None, program: list[str] | None = None,
           log=lambda _m: None, starting: bool = True) -> tuple[Path | None, dict | None]:
    """The update to run and its manifest, or (None, None) for the engine the app shipped with. Counts this start
    against an update that hasn't proven itself yet, and gives up on one that used up its tries or fails a check.
    Only the engine starting counts (`starting`): a one-off command run by hand (ken-engine --usage) uses an update
    that has already been tried out, and otherwise the app's own, without touching the count."""
    keys = TRUSTED_KEYS if keys is None else keys
    if not keys or not isinstance(shipped.get("serial"), int) or not shipped.get("fingerprint"):
        return None, None
    state = load_state(home)
    bad = [s for s in state.get("bad", []) if isinstance(s, int)]

    def drop(serial: int, why: str) -> None:
        log(f"engine update {serial} not used: {why}")
        if serial not in bad:
            bad.append(serial)
        state["bad"] = bad[-50:]
        if state.get("active") == serial:  # the one before it is the current one again
            state["active"], state["previous"] = state.get("previous"), None
        if state.get("previous") == serial:
            state["previous"] = None
        state.pop("unproven", None)
        save_state(home, state)

    for serial in (state.get("active"), state.get("previous")):
        if not isinstance(serial, int) or serial in bad:
            continue
        if serial <= shipped["serial"]:
            continue  # the app has since been updated past it
        folder = versions_dir(home) / str(serial)
        try:
            manifest = verify(folder, keys)
            if manifest["serial"] != serial:
                raise ValueError("it isn't the version its folder says")
        except (ValueError, OSError) as e:
            drop(serial, str(e))
            continue
        if manifest.get("fingerprint") != shipped["fingerprint"]:
            continue  # built for another app version's libraries: it waits for that app, it isn't bad
        unproven = state.get("unproven") or {}
        if unproven.get("serial") == serial and not starting:
            if not unproven.get("checked"):
                continue
        elif unproven.get("serial") == serial:
            if unproven.get("starts", 0) >= TRIES:
                drop(serial, f"it didn't stay up in {TRIES} starts")
                continue
            if not unproven.get("checked"):
                try:
                    check(folder, manifest, program or [sys.executable])
                except RuntimeError as e:
                    drop(serial, str(e))
                    continue
            state["unproven"] = {"serial": serial, "starts": unproven.get("starts", 0) + 1, "checked": True}
            save_state(home, state)
        return folder, manifest
    return None, None


def proven(home: Path, serial: int) -> None:
    """The update stayed up: it no longer has to prove itself."""
    state = load_state(home)
    if (state.get("unproven") or {}).get("serial") == serial:
        state.pop("unproven")
        save_state(home, state)


def activate(home: Path, serial: int) -> None:
    """Make a downloaded, verified update the one the next start runs, with the current one kept to fall back to."""
    state = load_state(home)
    if state.get("active") == serial:
        return
    if isinstance(state.get("active"), int) and (state.get("unproven") or {}).get("serial") != state["active"]:
        state["previous"] = state["active"]  # only one that has worked is worth going back to
    state["active"] = serial
    state["unproven"] = {"serial": serial, "starts": 0, "checked": False}
    state.pop("held_back", None)
    save_state(home, state)


def go_back(home: Path) -> int | None:
    """Their choice to go back to the version before: the current one is set aside until something newer comes.
    The serial now set to run (None: the engine the app shipped with)."""
    state = load_state(home)
    current, previous = state.get("active"), state.get("previous")
    if not isinstance(current, int):
        return None
    state["held_back"] = current  # not bad, just not wanted: the next update replaces it, this one isn't offered again
    state["active"], state["previous"] = (previous if isinstance(previous, int) else None), None
    state.pop("unproven", None)
    save_state(home, state)
    return state["active"]


def _pinned(home: Path) -> Path | None:
    """The folder the engine that started this process runs from. It was checked when that engine started; it only
    has to be one of the update folders, so the pin can't point the app at code from anywhere else."""
    value = os.environ.get(PIN, "")
    if not value:
        return None
    folder = Path(value).resolve()
    return folder if folder.parent == versions_dir(home).resolve() and (folder / "bot.py").is_file() else None


def here(home: Path) -> None:
    """Say this start is alive, in the engine's lock file (bot.one_engine writes the same pid again once it's up).
    Checking a new update takes longer than the 15 seconds the app gives an engine it can't find (desktop/main.cjs
    engineAlive, which reads the pid here): without this it would be started over mid-check, three times, and a good
    update dropped. Only when no engine holds the lock; never a reason not to start."""
    try:
        import fcntl
        with open(home / "engine.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock.seek(0)
            lock.truncate()
            lock.write(str(os.getpid()))
    except (ImportError, OSError):
        pass


def main() -> None:
    import runpy

    home = ken_home()
    if PIN in os.environ:  # started by a running engine (a command, a helper): the same version, no second opinion
        folder = _pinned(home)
    else:
        log = lambda m: print(f"{time.strftime('%Y-%m-%d %H:%M:%S')},000 WARNING {m}", file=sys.stderr, flush=True)
        if not sys.argv[1:]:
            here(home)
        try:
            folder, manifest = choose(home, bundled(), log=log, starting=not sys.argv[1:])
        except Exception as e:  # nothing about updates may ever keep Ken from starting
            log(f"engine updates skipped: {e!r}")
            folder, manifest = None, None
        if folder is not None and not sys.argv[1:] and (load_state(home).get("unproven") or {}).get("serial") == manifest["serial"]:
            timer = threading.Timer(PROVEN_AFTER, proven, (home, manifest["serial"]))
            timer.daemon = True
            timer.start()
        os.environ["KEN_ENGINE_SERIAL"] = str(manifest["serial"] if folder is not None else bundled().get("serial", ""))
    os.environ[PIN] = str(folder) if folder is not None else ""
    if folder is not None:
        sys.dont_write_bytecode = True  # a .pyc in the folder would be a file that isn't in the signed list
        sys.path.insert(0, str(folder))
        runpy.run_path(str(folder / "bot.py"), run_name="__main__")
    else:
        runpy.run_module("bot", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
