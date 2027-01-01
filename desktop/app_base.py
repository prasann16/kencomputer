"""What is inside the oldest Mac app that still takes engine updates: desktop/app-base.json, read from a real build.

An engine update is made for that app (desktop/engine_package.py): whatever the engine needs that isn't in the list
travels inside the update, so the list has to be what the app really has, not what we think it has. Run this only
when something can't travel (the packaging says so and names it), on a build that has it:

    uv run --no-project --with pyinstaller==6.22.3 --with packaging python desktop/app_base.py \\
        <folder with ken-engine and _internal> <app version> [--new]

Without --new the build keeps the fingerprint it was made with (describing an app that is already out). With --new
it gets a fresh one: updates made from then on are only for apps built after this file changed, and older apps stay
on the last update made for them until they install that build. Run from the repo root."""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from packaging.markers import Marker
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

root = Path(__file__).resolve().parent.parent


def modules(folder: Path) -> tuple[list[str], str]:
    """Every module the build can import, and its Python (3.13): the ones packed into the program, the ones in the
    zip beside it, the compiled ones as files, and the ones that are part of Python itself."""
    program, inside = folder / "ken-engine", folder / "_internal"
    archive = CArchiveReader(str(program))
    with tempfile.TemporaryDirectory() as tmp:
        pyz = Path(tmp) / "PYZ.pyz"
        pyz.write_bytes(archive.extract("PYZ.pyz"))
        found = set(ZlibArchiveReader(str(pyz)).toc)
    found |= {name for name, entry in archive.toc.items() if entry[4] == "m"}  # the few the program itself starts from
    with zipfile.ZipFile(inside / "base_library.zip") as z:
        found |= {re.sub(r"(/__init__)?\.pyc$", "", n).replace("/", ".") for n in z.namelist() if n.endswith(".pyc")}
    for path in inside.rglob("*.so"):
        name = re.sub(r"^python[\d.]+/lib-dynload/", "", path.relative_to(inside).as_posix())
        found.add(name.split(".")[0].replace("/", "."))
    with tempfile.TemporaryDirectory() as tmp:
        env = {"PATH": "/usr/bin:/bin", "HOME": tmp, "KEN_HOME": tmp, "KEN_ENGINE_SRC": ""}
        said = subprocess.run([str(program), "-c", "import sys, json; print(json.dumps([sys.version_info[:2], sys.builtin_module_names]))"],
                              check=True, capture_output=True, text=True, env=env, timeout=180).stdout
    version, builtin = json.loads(said.strip().splitlines()[-1])
    made_by_python = {"collections.abc", "os.path"}  # no file of their own: another module puts them in place
    return sorted(found | set(builtin) | made_by_python), ".".join(map(str, version))


def libraries(rev: str, python: str) -> dict[str, str]:
    """The version of every library the build was made from: requirements.txt as it was then, for a Mac."""
    text = subprocess.run(["git", "-C", str(root), "show", f"{rev}:requirements.txt"], check=True, capture_output=True, text=True).stdout
    mac = {"sys_platform": "darwin", "platform_system": "Darwin", "os_name": "posix", "platform_machine": "arm64",
           "python_version": python, "python_full_version": python + ".0", "implementation_name": "cpython",
           "platform_python_implementation": "CPython"}
    found = {}
    for line in text.splitlines():
        m = re.match(r"([A-Za-z0-9._-]+)==([^\s;]+)\s*(?:;\s*(.+))?$", line)
        if m and (not m[3] or Marker(m[3]).evaluate(mac)):
            found[re.sub(r"[-_.]+", "-", m[1]).lower()] = m[2]
    return found


if __name__ == "__main__":
    folder, app = Path(sys.argv[1]).resolve(), sys.argv[2]
    shipped = json.loads((folder / "_internal" / "engine.json").read_text())
    names, python = modules(folder)
    base = {"app": app, "rev": shipped["rev"], "python": python, "libraries": libraries(shipped["rev"], python), "modules": names}
    made_new = "--new" in sys.argv[3:]
    base["fingerprint"] = hashlib.sha256(json.dumps(base, sort_keys=True).encode()).hexdigest() if made_new else shipped["fingerprint"]
    (root / "desktop" / "app-base.json").write_text(json.dumps(base, indent=0, sort_keys=True) + "\n")
    print(f"{app}: Python {python}, {len(base['libraries'])} libraries, {len(names)} modules, fingerprint {base['fingerprint'][:12]}"
          + (" (new: older apps wait for this build)" if made_new else ""))
    os._exit(0)
