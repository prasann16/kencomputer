"""Which Claude Code and Codex a Mac app downloads (runtimes.py), kept current without a new app: once a day the
Runtimes workflow takes the newest release of each from PyPI, starts it and asks it what it offers through Ken's own
integration, and only then names it on the beta track (runtimes.json on the engine-beta release, beside the engine
updates). It reaches stable when a version is pushed to everyone (engine_track.py). A release that doesn't start or
answer is never named: every Ken stays on the one before.

    python desktop/runtime_pins.py newest <file>   the newest release of each on PyPI, with its wheels' checksums
    python desktop/runtime_pins.py same <a> <b>    exit 0 when both files name the same versions
    python desktop/runtime_pins.py check <file>    download each for this Mac, start it, ask it (runtimes.check), and
                                                   write the program's own version into the file. Run it with the
                                                   libraries an app has: the check is the compatibility rule.
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import runtimes  # noqa: E402

PACKAGES = {"claude": "claude-agent-sdk", "codex": "openai-codex-cli-bin"}
MACS = ("arm64", "x86_64")


def newest() -> dict:
    found = {}
    for name, package in PACKAGES.items():
        with urllib.request.urlopen(f"https://pypi.org/pypi/{package}/json", timeout=60) as r:
            release = json.load(r)
        wheels = {mac: next(f for f in release["urls"] if "macosx" in f["filename"] and f["filename"].endswith(f"_{mac}.whl") and not f.get("yanked"))
                  for mac in MACS}
        found[name] = {"version": release["info"]["version"],
                       "wheels": {mac: {"url": f["url"], "sha256": f["digests"]["sha256"]} for mac, f in wheels.items()}}
    return found


def same(a: dict, b: dict) -> bool:
    return all((a.get(name) or {}).get("version") == (b.get(name) or {}).get("version") for name in PACKAGES)


def check(pins: dict) -> dict:
    """Each one downloaded as an app would (checksum and all), started, and asked. Its own version goes in as `runs`."""
    with tempfile.TemporaryDirectory() as home:
        os.environ["KEN_HOME"] = home
        for name, pin in pins.items():
            program = runtimes._download(name, {"version": pin["version"], **pin["wheels"][platform.machine()]}, show=False)
            out = subprocess.run([program, "--version"], capture_output=True, text=True, timeout=60, check=True).stdout
            pin["runs"] = ".".join(map(str, runtimes._version(out)))
            assert pin["runs"], f"no version from {name} --version: {out!r}"
            asyncio.run(runtimes.check(name, program))
            print(f"{name} {pin['version']} (runs {pin['runs']}): started and answered", flush=True)
    return pins


if __name__ == "__main__":
    what, files = sys.argv[1], [Path(p) for p in sys.argv[2:]]
    if what == "newest":
        files[0].write_text(json.dumps(newest(), indent=1))
    elif what == "same":
        read = lambda p: json.loads(p.read_text() or "{}") if p.exists() else {}
        sys.exit(0 if same(read(files[0]), read(files[1])) else 1)
    elif what == "check":
        files[0].write_text(json.dumps(check(json.loads(files[0].read_text())), indent=1))
    else:
        sys.exit(__doc__)
