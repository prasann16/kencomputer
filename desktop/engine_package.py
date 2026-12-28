"""An engine update for the Mac app: Ken's own source and pages as one signed package (see launch.py, which decides
whether an installed app runs it). Also what an app build needs to say which updates fit it.

    python desktop/engine_package.py <out dir> [--channel beta] [--note "What changed"]...

Signs with the Ed25519 key in KEN_ENGINE_SIGNING_KEY (32 bytes, hex). Writes <serial>.tar.gz and <channel>.json, the
small file an app reads to learn there's something newer."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))

import launch  # noqa: E402

# What an update carries: the engine's modules and everything they read from beside themselves. Not launch.py (the
# part of the app an update can't change), and nothing that is built per Mac (libraries, runtimes.json, ffmpeg).
FOLDERS = ("web", "skills", "video/kit")
FILES = ("SOUL.template.md", "jobs.default.json", "data/browsers.json")
NOT_MODULES = {"launch.py", "winrun.py"}
# What an update must have been built against to run on an app: the libraries and how they were bundled. An update
# made after any of these changed waits for the app build that has them.
BUILT_FROM = ("requirements.txt", "desktop/gpu-voice.txt", "desktop/build_engine.py", "launch.py",
              "desktop/main.cjs", "desktop/preload.cjs", "data/browsers.json")  # the desktop app also reads the browser list


def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


def serial() -> int:
    """Which is newer, for an app and an update alike: how many commits main had when it was made."""
    return int(_git("rev-list", "--count", "HEAD"))


def imports() -> list[str]:
    """Every module from outside Ken that its code imports, anywhere (many are imported inside functions). The app
    only has the ones its build saw, so an update that imports one more can't run on it."""
    import ast

    own = {Path(n).stem for n in files() if n.endswith(".py") and "/" not in n} | {"launch"}
    found = set()
    for name in files():
        if not name.endswith(".py") or "/" in name:
            continue
        for node in ast.walk(ast.parse((root / name).read_bytes())):
            if isinstance(node, ast.Import):
                found |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.add(node.module)
    return sorted(m for m in found if m.split(".")[0] not in own)


def fingerprint() -> str:
    h = hashlib.sha256()
    for name in BUILT_FROM:
        h.update(name.encode() + b"\0" + (root / name).read_bytes() + b"\0")
    h.update("\n".join(imports()).encode())
    return h.hexdigest()


def shipped() -> dict:
    """build/engine.json for an app build: what launch.bundled() reads."""
    return {"serial": serial(), "fingerprint": fingerprint(), "rev": _git("rev-parse", "HEAD")}


def files() -> list[str]:
    tracked = _git("ls-files", "--", "*.py", *FOLDERS, *FILES).splitlines()
    return sorted(n for n in tracked if (("/" not in n and n.endswith(".py") and n not in NOT_MODULES)
                                         or n in FILES or n.startswith(tuple(f + "/" for f in FOLDERS))))


def build(out: Path, channel: str, notes: list[str], key_hex: str) -> Path:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(key_hex))
    names = files()
    assert "bot.py" in names
    manifest = json.dumps({
        **shipped(), "channel": channel, "notes": notes,
        "files": {n: hashlib.sha256((root / n).read_bytes()).hexdigest() for n in names},
    }, indent=1, sort_keys=True).encode()
    signature = key.sign(manifest).hex().encode()
    number = serial()
    out.mkdir(parents=True, exist_ok=True)
    package = out / f"{number}.tar.gz"
    with tarfile.open(package, "w:gz") as tar:
        for name, data in ((launch.MANIFEST, manifest), (launch.SIGNATURE, signature)):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
        for name in names:
            info = tarfile.TarInfo(name)
            data = (root / name).read_bytes()
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    (out / f"{channel}.json").write_text(json.dumps({
        "serial": number, "fingerprint": fingerprint(), "rev": _git("rev-parse", "HEAD"), "file": package.name, "notes": notes,
        "sha256": hashlib.sha256(package.read_bytes()).hexdigest(), "size": package.stat().st_size,
    }, indent=1))
    return package


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--channel", choices=("beta", "stable"), default="beta")
    ap.add_argument("--note", action="append", default=[])
    a = ap.parse_args()
    key = os.environ.get("KEN_ENGINE_SIGNING_KEY", "")
    if not key:
        raise SystemExit("KEN_ENGINE_SIGNING_KEY isn't set")
    print(build(a.out, a.channel, a.note, key))
