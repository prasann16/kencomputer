"""An engine update runs inside the built app's program (launch.py): its own code and pages, the build's libraries.

    python desktop/checks/update.py <path to ken-engine>

Makes an update from this checkout with a marker added, signed with a key made here, and puts it where the app keeps
updates. The build trusts only Ken's real key, so it must refuse to pick this one by itself; run as the version a
running engine hands down (KEN_ENGINE_SRC), it must be the update's code that answers, and a chat's command must go
through it. Run from the repo root."""
import base64
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

root = Path(__file__).resolve().parent.parent.parent
sys.path[:0] = [str(root), str(root / "desktop")]
import engine_package  # noqa: E402
import launch  # noqa: E402

engine = str(Path(sys.argv[1]).resolve())
key = Ed25519PrivateKey.generate()
seed = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()).hex()

with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp).resolve() / "ken"
    package = engine_package.build(Path(tmp) / "out", "beta", [], seed)
    serial = json.loads((Path(tmp) / "out" / "beta.json").read_text())["serial"]
    folder = launch.versions_dir(home) / str(serial + 1)
    folder.mkdir(parents=True)
    with tarfile.open(package) as tar:
        tar.extractall(folder, filter="data")
    env = {"PATH": "/usr/bin:/bin", "HOME": tmp, "KEN_HOME": str(home)}
    run = lambda args, **more: subprocess.run([engine, *args], capture_output=True, text=True, timeout=180, env={**env, **more})
    where = "import engine, web; print(engine.__file__); print(web.WEB_DIR)"

    # By itself the build doesn't run it: it isn't signed with a key the build trusts.
    launch.activate(home, serial + 1)
    r = run(["-c", where])
    assert r.returncode == 0 and str(folder) not in r.stdout, (r.stdout, r.stderr[-400:])

    # As the version a running engine hands down, the update's own code and pages answer, on the build's libraries.
    r = run(["-c", where + "; import aiohttp, av, faster_whisper"], KEN_ENGINE_SRC=str(folder))
    assert r.returncode == 0 and r.stdout.split() == [str(folder / "engine.py"), str(folder / "web")], (r.stdout, r.stderr[-400:])

    # A chat's command goes through it and comes back.
    r = run(["--held", str(home / "held"), "home", "30", base64.b64encode(b"echo hi; exit 3").decode()], KEN_ENGINE_SRC=str(folder))
    assert (r.returncode, r.stdout) == (3, "hi\n"), (r.returncode, r.stdout, r.stderr[-400:])

    # A folder that isn't one of the update folders is never run, whatever the variable says.
    r = run(["-c", where], KEN_ENGINE_SRC=str(root))
    assert r.returncode == 0 and str(root / "engine.py") not in r.stdout, (r.stdout, r.stderr[-400:])

    # The built program can reach where updates are published (its own certificates, GitHub's redirect to the file).
    r = run(["-c", "import engine_updates; print(len(engine_updates._get('https://github.com/prasann16/kencomputer/releases/latest/download/latest-mac.yml', 1 << 20)) > 0)"],
            KEN_ENGINE_SRC=str(folder))
    assert r.returncode == 0 and r.stdout.strip() == "True", (r.stdout, r.stderr[-400:])

    # And the try-out the app gives an update before it first runs passes for this one.
    os.environ.update(env)
    launch.check(folder, launch.read_manifest(folder, (key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex(),)), [engine])
print("an engine update runs inside the app's program")
