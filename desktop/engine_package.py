"""An engine update for the Mac app: Ken's own source and pages as one signed package (see launch.py, which decides
whether an installed app runs it), with any library the app doesn't have yet inside it. Also what an app build needs
to say which updates fit it.

    python desktop/engine_package.py <out dir> [--channel beta] [--note "What changed"]...

Signs with the Ed25519 key in KEN_ENGINE_SIGNING_KEY (32 bytes, hex). Writes <serial>.tar.gz and <channel>.json, the
small file an app reads to learn there's something newer. Needs uv when there is a library to bring."""
from __future__ import annotations

import argparse
import ast
import functools
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))

import launch  # noqa: E402

# What an update carries: the engine's modules and everything they read from beside themselves. Not launch.py (the
# part of the app an update can't change), and nothing that is built per Mac (runtimes.json, ffmpeg).
FOLDERS = ("web", "skills", "video/kit", "device/program")
FILES = ("SOUL.template.md", "jobs.default.json", "data/browsers.json", "data/providers.json")
NOT_MODULES = {"launch.py", "winrun.py"}
# The oldest app that still takes updates, read from a real build (desktop/app_base.py): its Python, its libraries
# and every module it can import. An update is made for that app, so it runs on every app since. What the engine
# needs beyond it travels in the update's libs/ folder (bot.py puts it on the path, after the app's own), so a new
# library never needs a new app. Only what can't travel does, and then build() says so and names it.
BASE = json.loads((root / "desktop" / "app-base.json").read_text())
LIBS = "libs"
PROOF = "carried.py"  # imports what was brought, so the try-out every app gives an update (launch.check) proves it there
SPEEDUPS = {"websockets"}  # their compiled part is only there for speed: left out, the Python one runs
ONLY_WINDOWS = {"msvcrt", "_winapi", "winreg"}


class CantTravel(Exception):
    """The engine needs something an update can't bring: it takes a new app build (desktop/app_base.py says how)."""


def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


def serial() -> int:
    """Which is newer, for an app and an update alike: how many commits main had when it was made."""
    return int(_git("rev-list", "--count", "HEAD"))


def _named(source: bytes) -> set[str]:
    """Every module a file imports, anywhere in it (many are imported inside functions)."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module)
    return found


def imports() -> list[str]:
    """Every module from outside Ken that its code imports. The app only has the ones its build saw, so the rest
    have to come with the update."""
    own = {Path(n).stem for n in files() if n.endswith(".py") and "/" not in n} | {"launch"}
    found = set()
    for name in files():
        if name.endswith(".py") and "/" not in name:
            found |= _named((root / name).read_bytes())
    return sorted(m for m in found if m.split(".")[0] not in own)


def fingerprint() -> str:
    """Which apps an update is for: the same for every app since the base one, whatever the engine has come to need."""
    return BASE["fingerprint"]


def _compiles(name: str, data: bytes) -> bool:
    """Whether a file can go in an update: the app refuses one with a .py that doesn't compile, and a library has
    those (a template, a file for another Python). Nothing imports them, so they stay behind."""
    try:
        compile(data, name, "exec")
        return True
    except SyntaxError:
        return False


def _name(library: str) -> str:
    return re.sub(r"[-_.]+", "-", library).lower()


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", text.split("+")[0])[:4])


def new_libraries() -> list[str]:
    """The lines of requirements.txt for libraries the base app was built without. A library it has stays the
    version it has, so one the engine now needs newer (its floor in requirements.in was raised) can't travel."""
    for line in (root / "requirements.in").read_text().splitlines():
        m = re.match(r"([A-Za-z0-9._-]+)\s*>=\s*([0-9][0-9.]*)", line)
        have = BASE["libraries"].get(_name(m[1])) if m else None
        if have and _version(have) < _version(m[2]):
            raise CantTravel(f"the engine needs {m[1]} {m[2]} or newer and the app has {have}")
    lines = [l for l in (root / "requirements.txt").read_text().splitlines() if re.match(r"[A-Za-z0-9]", l)]
    return [l for l in lines if _name(re.match(r"[A-Za-z0-9._-]+", l)[0]) not in BASE["libraries"]]


def fetch(lines: list[str], into: Path) -> None:
    """Those libraries as files, the ones a Mac with the app's Python gets (uv, as a build installs them)."""
    wanted = into.parent / "new.txt"
    wanted.write_text("\n".join(lines) + "\n")
    subprocess.run(["uv", "pip", "install", "-q", "--target", str(into), "--no-deps", "--python-version", BASE["python"],
                    "--python-platform", "aarch64-apple-darwin", "-r", str(wanted)], check=True)


@functools.lru_cache
def _stdlib() -> Path:
    """Python's own modules as source, from the app's version of Python."""
    if "%d.%d" % sys.version_info[:2] == BASE["python"]:
        return Path(sysconfig.get_path("stdlib"))
    return Path(subprocess.run(["uv", "run", "-q", "--no-project", "--python", BASE["python"], "python", "-c",
                                "import sysconfig; print(sysconfig.get_path('stdlib'))"],
                               check=True, capture_output=True, text=True).stdout.strip())


def carried() -> tuple[dict[str, bytes], list[str]]:
    """What the engine needs and the base app doesn't have: the files of the update's libs/ folder, and the modules
    the engine imports from them. They are the libraries added to requirements.txt since, and modules of Python
    itself the app's build left out (it only packs the ones it saw imported). Only Python source can come this way:
    it runs on both kinds of Mac and needs no signing. CantTravel for anything the engine imports that can't."""
    have, found = set(BASE["modules"]), {}
    with tempfile.TemporaryDirectory() as tmp:
        site, lines = Path(tmp) / "site", new_libraries()
        if lines:
            fetch(lines, site)
        for path in sorted(p for p in site.rglob("*") if p.is_file() and not p.is_symlink()):
            name = path.relative_to(site).as_posix()
            if name.startswith(("bin/", ".")) or "__pycache__/" in name or name.endswith(".pyc"):
                continue
            if path.suffix in (".so", ".dylib"):
                if name.split("/")[0] in SPEEDUPS:
                    continue
                raise CantTravel(f"{name.split('/')[0]} has a compiled part ({name})")
            data = path.read_bytes()
            if not name.endswith(".py") or _compiles(name, data):
                found[name] = data

    def has(module: str) -> bool:
        path = module.replace(".", "/")
        return module in have or f"{path}.py" in found or f"{path}/__init__.py" in found

    def bring(module: str, must: bool) -> None:
        """A module of Python itself the app lacks, and what it imports in turn."""
        top = module.split(".")[0]
        if has(module) or top in ONLY_WINDOWS:
            return
        # Not a new library, or one more piece of something the app has (its own copy is found first, so the
        # piece can't be added beside it), or compiled: for the engine that's the end, a library copes without.
        sources = []
        if not has(top):
            stdlib = _stdlib()  # a module of Python itself is one with its source there, by its exact name
            there = set(os.listdir(stdlib))
            sources = [stdlib / f"{top}.py"] if f"{top}.py" in there else sorted((stdlib / top).rglob("*.py")) if top in there else []
        if not sources:
            if must:
                raise CantTravel(f"the engine imports {module}, which the app doesn't have and an update can't bring")
            return
        sources = [s for s in sources if _compiles(s.name, s.read_bytes())]
        for source in sources:
            found[source.relative_to(stdlib).as_posix()] = source.read_bytes()
        for source in sources:
            for name in sorted(_named(source.read_bytes())):
                bring(name, False)

    for name, data in sorted(found.items()):  # what the new libraries import from Python itself
        if name.endswith(".py"):
            for module in sorted(_named(data)):
                bring(module, False)
    brought = []
    for module in imports():
        if module not in have and module.split(".")[0] not in ONLY_WINDOWS:
            bring(module, True)
            brought.append(module)
    return found, brought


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
    content = {n: (root / n).read_bytes() for n in names}
    libs, brought = carried()
    content.update({f"{LIBS}/{name}": data for name, data in libs.items()})
    if brought:
        content[PROOF] = ("# Made with the update: what it brought for the engine, imported when an app tries the update out.\n"
                          + "".join(f"import {m}\n" for m in brought)).encode()
    names = sorted(content)
    manifest = json.dumps({
        **shipped(), "channel": channel, "notes": notes,
        "files": {n: hashlib.sha256(content[n]).hexdigest() for n in names},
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
            data = content[name]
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
    try:
        print(build(a.out, a.channel, a.note, key))
    except CantTravel as e:
        raise SystemExit(f"No engine update was made: {e}. This one needs a new app build first (desktop/app_base.py).")
