"""Engine updates for the Mac app (launch.py): which version runs is decided by the part of the app an update can't
change. Only a signed, untouched update built for this app runs; one that doesn't start is dropped by itself."""
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import launch  # noqa: E402

KEY = Ed25519PrivateKey.generate()
PUBLIC = (KEY.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex(),)
SHIPPED = {"serial": 100, "fingerprint": "libs-a"}
BOT = "import sys\nprint('update engine', sys.argv[1:])\n"


def update(home: Path, serial: int, fingerprint: str = "libs-a", key=KEY, files: dict | None = None) -> Path:
    folder = launch.versions_dir(home) / str(serial)
    files = {"bot.py": BOT, "web/app.js": "// pages", **(files or {})}
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    manifest = json.dumps({"serial": serial, "fingerprint": fingerprint,
                           "files": {n: hashlib.sha256(t.encode()).hexdigest() for n, t in files.items()}}).encode()
    (folder / launch.MANIFEST).write_bytes(manifest)
    (folder / launch.SIGNATURE).write_text(key.sign(manifest).hex())
    return folder


@pytest.fixture
def checked(monkeypatch):
    """The try-out before an update first runs (launch.check), recorded instead of run: it needs the built app."""
    seen = []
    monkeypatch.setattr(launch, "check", lambda folder, manifest, program: seen.append(manifest["serial"]))
    return seen


def choose(home):
    return launch.choose(home, SHIPPED, PUBLIC, program=["ken-engine"])


def test_no_update_and_no_key_mean_the_engine_the_app_shipped_with(tmp_path, checked):
    assert choose(tmp_path) == (None, None)
    update(tmp_path, 101)
    launch.activate(tmp_path, 101)
    assert launch.choose(tmp_path, SHIPPED, ()) == (None, None)  # a build that trusts no key runs no update
    assert launch.choose(tmp_path, {}, PUBLIC) == (None, None)  # nor one that doesn't know what it is


def test_a_signed_update_runs_and_is_tried_out_once_first(tmp_path, checked):
    folder = update(tmp_path, 101)
    launch.activate(tmp_path, 101)
    got, manifest = choose(tmp_path)
    assert got == folder and manifest["serial"] == 101 and checked == [101]
    choose(tmp_path)
    assert checked == [101]


@pytest.mark.parametrize("tamper, why", [
    (lambda f: (f / "bot.py").write_text("import os  # changed"), "was changed"),
    (lambda f: (f / "web" / "app.js").unlink(), "is missing"),
    (lambda f: (f / launch.SIGNATURE).write_text("00" * 64), "isn't signed by Ken"),
    (lambda f: (f / "web" / "app.js").unlink() or (f / "web" / "app.js").symlink_to("/etc/hosts"), "is missing"),
])
def test_an_update_that_isnt_exactly_what_was_signed_never_runs(tmp_path, checked, tamper, why):
    folder = update(tmp_path, 101)
    launch.activate(tmp_path, 101)
    tamper(folder)
    said = []
    assert launch.choose(tmp_path, SHIPPED, PUBLIC, log=said.append) == (None, None)
    assert why in said[0] and checked == []
    assert 101 in launch.load_state(tmp_path)["bad"]  # and it isn't looked at again


def test_anything_added_to_an_update_is_removed_before_it_runs(tmp_path, checked):
    folder = update(tmp_path, 101)
    launch.activate(tmp_path, 101)
    (folder / "json.py").write_text("planted, to be imported ahead of the real one")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "bot.cpython-313.pyc").write_bytes(b"planted")
    (folder / "web" / ".DS_Store").write_bytes(b"Finder")
    (folder / "os.py").symlink_to("/etc/hosts")
    assert choose(tmp_path)[0] == folder  # it's still Ken's update, and now only Ken's update
    left = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if not p.is_dir())
    assert left == [launch.MANIFEST, launch.SIGNATURE, "bot.py", "web/app.js"]


def test_signed_by_someone_else_is_not_signed(tmp_path, checked):
    update(tmp_path, 101, key=Ed25519PrivateKey.generate())
    launch.activate(tmp_path, 101)
    assert choose(tmp_path) == (None, None)


def test_an_update_for_other_libraries_waits_and_an_older_one_is_passed_over(tmp_path, checked):
    update(tmp_path, 101, fingerprint="libs-b")
    launch.activate(tmp_path, 101)
    assert choose(tmp_path) == (None, None)
    assert 101 not in launch.load_state(tmp_path).get("bad", [])  # not bad: the app that has those libraries runs it
    update(tmp_path, 90)
    launch.activate(tmp_path, 90)
    assert choose(tmp_path) == (None, None)  # the app is already newer than it


def test_an_update_that_doesnt_stay_up_is_dropped_for_the_one_before(tmp_path, checked):
    first = update(tmp_path, 101)
    launch.activate(tmp_path, 101)
    assert choose(tmp_path)[0] == first
    launch.proven(tmp_path, 101)  # it stayed up
    second = update(tmp_path, 102)
    launch.activate(tmp_path, 102)
    for _ in range(launch.TRIES):  # it starts, and is gone again before it's proven, each time
        assert choose(tmp_path)[0] == second
    said = []
    got, manifest = launch.choose(tmp_path, SHIPPED, PUBLIC, log=said.append)
    assert got == first and manifest["serial"] == 101 and "didn't stay up" in said[0]
    assert launch.load_state(tmp_path)["bad"] == [102]
    assert choose(tmp_path)[0] == first  # and stays dropped


def test_an_update_that_fails_its_try_out_never_becomes_the_engine(tmp_path, monkeypatch):
    update(tmp_path, 101)
    launch.activate(tmp_path, 101)

    def fails(folder, manifest, program):
        raise RuntimeError("--held failed: another Ken engine is running")
    monkeypatch.setattr(launch, "check", fails)
    said = []
    assert launch.choose(tmp_path, SHIPPED, PUBLIC, log=said.append) == (None, None)
    assert "--held failed" in said[0] and launch.load_state(tmp_path)["bad"] == [101]


def test_an_update_that_stays_up_is_proven_and_stops_counting(tmp_path, checked):
    update(tmp_path, 101)
    launch.activate(tmp_path, 101)
    choose(tmp_path)
    launch.proven(tmp_path, 101)
    for _ in range(launch.TRIES + 2):
        assert choose(tmp_path)[0] is not None
    assert "unproven" not in launch.load_state(tmp_path)


def test_going_back_sets_the_current_one_aside_until_something_newer(tmp_path, checked):
    first = update(tmp_path, 101)
    launch.activate(tmp_path, 101)
    choose(tmp_path)
    launch.proven(tmp_path, 101)
    update(tmp_path, 102)
    launch.activate(tmp_path, 102)
    choose(tmp_path)
    launch.proven(tmp_path, 102)
    assert launch.go_back(tmp_path) == 101
    assert choose(tmp_path)[0] == first and launch.load_state(tmp_path)["held_back"] == 102
    assert launch.go_back(tmp_path) is None  # and from the first one, back to the engine the app shipped with
    assert choose(tmp_path) == (None, None)
    third = update(tmp_path, 103)
    launch.activate(tmp_path, 103)
    assert choose(tmp_path)[0] == third and "held_back" not in launch.load_state(tmp_path)


def test_what_the_engine_starts_as_itself_runs_the_same_version(tmp_path, monkeypatch):
    folder = update(tmp_path, 101)
    monkeypatch.setenv(launch.PIN, str(folder))
    assert launch._pinned(tmp_path) == folder.resolve()
    monkeypatch.setenv(launch.PIN, "")
    assert launch._pinned(tmp_path) is None  # the engine the app shipped with
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "bot.py").write_text("print('not Ken')")
    monkeypatch.setenv(launch.PIN, str(elsewhere))
    assert launch._pinned(tmp_path) is None  # only ever one of the update folders


def test_the_package_the_release_makes_is_one_the_app_accepts(tmp_path):
    import tarfile

    sys.path.insert(0, str(ROOT / "desktop"))
    import engine_package

    seed = KEY.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()).hex()
    package = engine_package.build(tmp_path / "out", "beta", ["Commands in a chat no longer hang"], seed)
    pointer = json.loads((tmp_path / "out" / "beta.json").read_text())
    assert pointer["file"] == package.name and pointer["sha256"] == hashlib.sha256(package.read_bytes()).hexdigest()
    folder = launch.versions_dir(tmp_path) / str(pointer["serial"])
    folder.mkdir(parents=True)
    with tarfile.open(package) as tar:
        tar.extractall(folder, filter="data")
    manifest = launch.verify(folder, PUBLIC)
    assert manifest["serial"] == pointer["serial"] and manifest["fingerprint"] == engine_package.fingerprint()
    names = set(manifest["files"])
    assert {"bot.py", "engine.py", "held.py", "web/app.js", "SOUL.template.md", "jobs.default.json"} <= names
    assert {"safari.py", "data/browsers.json", "data/providers.json", "providers.py"} <= names
    assert "launch.py" not in names and not any(n.startswith(("tests/", "desktop/")) for n in names)
    # What the engine needs and the released app lacks is in it, with the module that proves it at the app's try-out.
    assert {"libs/esptool/__init__.py", "libs/serial/tools/__init__.py", "carried.py"} <= names
    assert "import esptool\n" in (folder / "carried.py").read_text()
    launch._compiles(folder, manifest)


# ------------------------------------------------------------------ fetching one (engine_updates.py)

def published(tmp_path, monkeypatch, shipped_serial_below=1):
    """A real package from this checkout, signed with the test key, and an app that shipped just before it."""
    sys.path.insert(0, str(ROOT / "desktop"))
    import engine_package
    import engine_updates

    seed = KEY.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()).hex()
    package = engine_package.build(tmp_path / "out", "beta", ["Hide the sidebar"], seed)
    pointer = json.loads((tmp_path / "out" / "beta.json").read_text())
    monkeypatch.setattr(launch, "TRUSTED_KEYS", PUBLIC)
    monkeypatch.setattr(launch, "bundled", lambda: {"serial": pointer["serial"] - shipped_serial_below, "fingerprint": pointer["fingerprint"]})
    monkeypatch.setenv("KEN_ENGINE_SRC", "")
    monkeypatch.setenv("KEN_APP_VERSION", "0.1.39-beta.5")
    served = {"beta.json": json.dumps(pointer).encode(), package.name: package.read_bytes()}
    fetched = []
    monkeypatch.setattr(engine_updates, "_get", lambda url, limit: fetched.append(url) or served[url.rsplit("/", 1)[1]])
    return engine_updates, pointer, served, fetched


def test_a_newer_update_is_fetched_put_in_place_and_set_to_run_next(tmp_path, monkeypatch, checked):
    updates, pointer, _served, fetched = published(tmp_path, monkeypatch)
    home = tmp_path / "ken"
    assert updates.track(home) == "beta" and fetched == []
    assert updates.look(home, launch) == pointer["serial"]
    assert fetched[0].endswith("/engine-beta/beta.json")
    folder, manifest = launch.choose(home, launch.bundled(), PUBLIC, program=["ken-engine"])
    assert folder == launch.versions_dir(home) / str(pointer["serial"]) and manifest["notes"] == ["Hide the sidebar"]
    assert updates.status(home)["waiting"] == pointer["serial"]
    assert updates.look(home, launch) is None  # already in place: not fetched twice
    assert not list(launch.versions_dir(home).glob(".new-*"))


def test_nothing_is_fetched_that_this_app_shouldnt_run(tmp_path, monkeypatch, checked):
    updates, pointer, served, fetched = published(tmp_path, monkeypatch, shipped_serial_below=0)
    home = tmp_path / "ken"
    assert updates.look(home, launch) is None and len(fetched) == 1  # the app already has it: only the small file was read
    monkeypatch.setattr(launch, "bundled", lambda: {"serial": pointer["serial"] - 1, "fingerprint": "other libraries"})
    assert updates.look(home, launch) is None  # made for an app with other libraries
    monkeypatch.setattr(launch, "bundled", lambda: {"serial": pointer["serial"] - 1, "fingerprint": pointer["fingerprint"]})
    launch.save_state(home, {"bad": [pointer["serial"]]})
    assert updates.look(home, launch) is None  # failed here before
    launch.save_state(home, {"held_back": pointer["serial"]})
    assert updates.look(home, launch) is None  # they went back from it
    assert len(fetched) == 4 and not launch.versions_dir(home).exists()


def two_tracks(tmp_path, monkeypatch):
    """Beta has the newest version, stable the one before it; the app (a released one) shipped before both."""
    sys.path.insert(0, str(ROOT / "desktop"))
    import engine_package
    monkeypatch.setattr(engine_package, "serial", lambda: 1000)  # not the checkout's own count: a shallow one has 1
    updates, newer, served, fetched = published(tmp_path, monkeypatch, shipped_serial_below=2)
    seed = KEY.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()).hex()
    monkeypatch.setattr(engine_package, "serial", lambda: newer["serial"] - 1)
    package = engine_package.build(tmp_path / "older", "stable", ["The one before"], seed)
    older = json.loads((tmp_path / "older" / "stable.json").read_text())
    assert older["serial"] == newer["serial"] - 1 and older["fingerprint"] == newer["fingerprint"]
    served.update({"stable.json": json.dumps(older).encode(), package.name: package.read_bytes()})
    monkeypatch.setenv("KEN_APP_VERSION", "0.1.39")
    monkeypatch.setattr(updates, "LOOK_NOW", False)
    monkeypatch.setattr(updates, "RESTART", False)
    return updates, newer, older, served, fetched


def runs(home, monkeypatch):
    """Ken restarted: the version the launcher picks is the one running. Its serial (None: the app's own)."""
    folder, manifest = launch.choose(home, launch.bundled(), PUBLIC, program=["ken-engine"])
    monkeypatch.setenv("KEN_ENGINE_SRC", str(folder) if folder else "")
    if folder:
        launch.proven(home, manifest["serial"])
    return manifest["serial"] if folder else None


def test_stable_unless_they_switch_to_beta_and_each_runs_what_its_track_names(tmp_path, monkeypatch, checked):
    """The switch in Settings. Stable (the default) asks only for what was pushed to everyone; beta for the newest.
    Back on stable, Ken goes back to the version everyone has."""
    updates, newer, older, _served, fetched = two_tracks(tmp_path, monkeypatch)
    home = tmp_path / "ken"
    assert updates.track(home) == "stable" and updates.status(home)["track"] == "stable"
    assert updates.look(home, launch) == older["serial"]
    assert fetched[-2].endswith("/engine-stable/stable.json") and fetched[-1].endswith(f"/engine-stable/{older['file']}")
    assert not any("engine-beta" in url for url in fetched)  # on stable, beta is never even asked about
    assert runs(home, monkeypatch) == older["serial"] and updates.look(home, launch) is None

    updates.set_track(home, "beta")
    assert updates.LOOK_NOW and updates.track(home) == "beta" and updates.status(home)["track"] == "beta"
    assert updates.look(home, launch) == newer["serial"] and fetched[-1].endswith(f"/engine-beta/{newer['file']}")
    assert runs(home, monkeypatch) == newer["serial"] and updates.look(home, launch) is None

    updates.set_track(home, "stable")
    updates.set_track(home, "stable")  # twice is fine
    assert updates.look(home, launch) == older["serial"] and fetched[-2].endswith("/engine-stable/stable.json")
    assert runs(home, monkeypatch) == older["serial"] and updates.look(home, launch) is None
    with pytest.raises(ValueError):
        updates.set_track(home, "nightly")
    assert updates.track(home) == "stable"


def test_pushing_to_everyone_moves_stable_and_the_undo_moves_it_back(tmp_path, monkeypatch, checked):
    """Stable is only a small file naming a version. Named the beta version, every stable app takes it; named the
    one before again (the undo for everyone), every stable app goes back to it, and forward again when asked."""
    updates, newer, older, served, _fetched = two_tracks(tmp_path, monkeypatch)
    home = tmp_path / "ken"
    assert updates.look(home, launch) == older["serial"] and runs(home, monkeypatch) == older["serial"]
    package = served[newer["file"]]

    served["stable.json"] = json.dumps(newer).encode()  # push to everyone
    assert updates.look(home, launch) == newer["serial"] and runs(home, monkeypatch) == newer["serial"]
    assert updates.look(home, launch) is None

    served["stable.json"] = json.dumps(older).encode()  # undo
    assert updates.look(home, launch) == older["serial"] and runs(home, monkeypatch) == older["serial"]
    assert updates.status(home) == {**updates.status(home), "serial": older["serial"], "update": True, "waiting": None}
    assert updates.look(home, launch) is None  # and it stays there: nothing pulls it forward again

    served["stable.json"] = json.dumps(newer).encode()  # the fixed version, or the same one again, pushed later
    served[newer["file"]] = package
    assert updates.look(home, launch) == newer["serial"] and runs(home, monkeypatch) == newer["serial"]


def test_an_undo_never_brings_back_a_version_that_failed_here_or_that_they_left(tmp_path, monkeypatch, checked):
    updates, newer, older, served, fetched = two_tracks(tmp_path, monkeypatch)
    home = tmp_path / "ken"
    served["stable.json"] = json.dumps(newer).encode()
    assert updates.look(home, launch) == newer["serial"] and runs(home, monkeypatch) == newer["serial"]
    served["stable.json"] = json.dumps(older).encode()
    launch.save_state(home, {**launch.load_state(home), "bad": [older["serial"]]})
    count = len(fetched)
    assert updates.look(home, launch) is None and len(fetched) == count + 1  # only the small file was read
    assert runs(home, monkeypatch) == newer["serial"]
    # Their own "Go back to the version before" on this Mac holds against the track naming that version again.
    launch.save_state(home, {**launch.load_state(home), "bad": []})
    served["stable.json"] = json.dumps(newer).encode()
    assert updates.go_back(home) is not None and runs(home, monkeypatch) is None
    assert updates.look(home, launch) is None and runs(home, monkeypatch) is None


def test_a_track_behind_this_app_means_the_engine_the_app_shipped_with(tmp_path, monkeypatch, checked):
    """Beta ran something newer; stable names a version this app already shipped past (or one for an older app).
    Back on stable, the app's own engine runs: nothing older than the app is ever put in place."""
    updates, newer, older, served, fetched = two_tracks(tmp_path, monkeypatch)
    home = tmp_path / "ken"
    monkeypatch.setattr(launch, "bundled", lambda: {"serial": older["serial"], "fingerprint": newer["fingerprint"]})
    assert updates.look(home, launch) is None and not launch.versions_dir(home).exists()  # stable is what it shipped with
    updates.set_track(home, "beta")
    assert updates.look(home, launch) == newer["serial"] and runs(home, monkeypatch) == newer["serial"]
    updates.set_track(home, "stable")
    assert updates.look(home, launch) == older["serial"]  # the app's own serial: restart into it
    assert runs(home, monkeypatch) is None and updates.status(home)["update"] is False
    assert not (launch.versions_dir(home) / older["file"][:-7]).exists()  # the older package was never fetched
    assert updates.look(home, launch) is None
    # A track with nothing sensible in it changes nothing.
    updates.set_track(home, "beta")
    assert updates.look(home, launch) == newer["serial"] and runs(home, monkeypatch) == newer["serial"]
    updates.set_track(home, "stable")
    for junk in ({}, {"serial": "7"}, {"serial": 0}, {"serial": newer["serial"] + 5, "fingerprint": "other libraries"}):
        served["stable.json"] = json.dumps(junk).encode()
        assert updates.look(home, launch) is None and runs(home, monkeypatch) == newer["serial"]


def test_a_beta_build_of_the_app_follows_beta_until_they_say_stable(tmp_path, monkeypatch, checked):
    updates, newer, older, _served, fetched = two_tracks(tmp_path, monkeypatch)
    monkeypatch.setenv("KEN_APP_VERSION", "0.1.40-beta.1")
    home = tmp_path / "ken"
    assert updates.track(home) == "beta" and updates.look(home, launch) == newer["serial"]
    assert fetched[0].endswith("/engine-beta/beta.json")
    updates.set_track(home, "stable")
    assert updates.track(home) == "stable"
    (home / "engine" / "track").write_text("something else\n")  # a file that says nothing: the default again
    assert updates.track(home) == "beta"


async def test_switching_track_looks_right_away_and_restarts_when_quiet(tmp_path, monkeypatch, checked):
    """Settings' switch through the app's own door, then the watcher: no waiting for the hourly look."""
    import asyncio
    import types
    import web
    updates, newer, _older, _served, fetched = two_tracks(tmp_path, monkeypatch)
    monkeypatch.delenv("KEN_NO_AUTOUPDATE", raising=False)
    home = tmp_path / "ken"
    naps = []

    async def nap(seconds):
        naps.append(seconds)
        await asyncio.sleep(0)
        if len(naps) > 500:
            raise AssertionError("the watcher never looked")

    asked = {}

    async def body(_request):
        return asked

    app = types.SimpleNamespace(engine=types.SimpleNamespace(home=home), _body=body)
    put = lambda: web.WebApp.engine_update(app, types.SimpleNamespace(method="PUT"))
    assert (await put()).status == 400 and updates.track(home) == "stable"  # nothing said: nothing changes
    asked["track"] = "nightly"
    assert (await put()).status == 400 and updates.track(home) == "stable"
    asked["track"] = "beta"
    assert json.loads((await put()).body)["track"] == "beta" and updates.track(home) == "beta"

    monkeypatch.setattr(updates, "asyncio", types.SimpleNamespace(sleep=nap, to_thread=asyncio.to_thread))
    restarted = []
    await updates.watch(home, lambda: False, lambda: restarted.append(True))
    assert restarted == [True] and sum(naps) < updates.FIRST_LOOK  # well inside the settling time, not an hour on
    assert fetched[0].endswith("/engine-beta/beta.json") and launch.load_state(home)["active"] == newer["serial"]

    asked["track"] = "stable"
    assert json.loads((await put()).body)["track"] == "stable" and updates.track(home) == "stable"
    monkeypatch.setattr(updates, "launcher", lambda: None)  # from source there is nothing to switch
    asked["track"] = "beta"
    assert (await put()).status == 400 and updates.track(home) == "stable"


def test_a_download_that_isnt_what_was_published_is_never_put_in_place(tmp_path, monkeypatch, checked):
    updates, pointer, served, _fetched = published(tmp_path, monkeypatch)
    home = tmp_path / "ken"
    name = pointer["file"]
    served[name] = served[name] + b"x"
    with pytest.raises(ValueError, match="doesn't match"):
        updates.look(home, launch)
    # The right bytes for the small file's checksum, but not signed by Ken: the launcher's check refuses it.
    import engine_package
    other = Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()).hex()
    forged = engine_package.build(tmp_path / "forged", "beta", [], other)
    served[name] = forged.read_bytes()
    served["beta.json"] = (tmp_path / "forged" / "beta.json").read_bytes()
    with pytest.raises(ValueError, match="isn't signed by Ken"):
        updates.look(home, launch)
    assert launch.load_state(home) == {} and not [p for p in launch.versions_dir(home).glob("*")]


def test_from_source_and_in_an_app_without_the_launcher_there_are_no_updates(tmp_path, monkeypatch):
    import engine_updates
    monkeypatch.delenv("KEN_ENGINE_SRC", raising=False)
    assert engine_updates.launcher() is None and engine_updates.status(tmp_path) is None
    assert engine_updates.go_back(tmp_path) is None


def test_a_command_run_by_hand_never_counts_as_a_start(tmp_path, checked):
    folder = update(tmp_path, 101)
    launch.activate(tmp_path, 101)
    by_hand = lambda: launch.choose(tmp_path, SHIPPED, PUBLIC, program=["ken-engine"], starting=False)
    assert by_hand() == (None, None) and checked == []  # not tried out yet: the app's own engine answers
    assert choose(tmp_path)[0] == folder  # the engine starts on it
    for _ in range(launch.TRIES + 2):
        assert by_hand()[0] == folder
    assert launch.load_state(tmp_path)["unproven"]["starts"] == 1


def test_an_update_brings_what_the_app_was_built_without(tmp_path, monkeypatch):
    """A new library, or a module of Python the app's build left out, travels in the update: the app it is made for
    stays the same one (the fingerprint), so no new app build is needed for it."""
    sys.path.insert(0, str(ROOT / "desktop"))
    import engine_package

    def fetch(lines, into):
        assert [l.split("==")[0] for l in lines] == ["newlib"]  # only what the app lacks is fetched
        for name, text in {"newlib/__init__.py": "import wave", "newlib/data.json": "{}", "newlib/py2.py": "print 'old'",
                           "newlib-1.0.dist-info/METADATA": "Name: newlib", "bin/newlib": "#!python", "websockets/speedups.so": "x"}.items():
            (into / name).parent.mkdir(parents=True, exist_ok=True)
            (into / name).write_text(text)

    monkeypatch.setattr(engine_package, "fetch", fetch)
    monkeypatch.setattr(engine_package, "imports", lambda: ["_winapi", "aiohttp", "newlib", "wave"])
    monkeypatch.setattr(engine_package, "BASE", {**engine_package.BASE, "libraries": {"aiohttp": "3.14.3"}})
    monkeypatch.setattr(engine_package, "root", tmp_path)
    (tmp_path / "requirements.in").write_text("aiohttp>=3.14\nnewlib\n")
    (tmp_path / "requirements.txt").write_text("aiohttp==3.15.0\n    # via -r requirements.in\nnewlib==1.0\n")
    libs, brought = engine_package.carried()
    assert brought == ["newlib", "wave"]  # not what the app has, nor what only Windows has
    assert set(libs) == {"newlib/__init__.py", "newlib/data.json", "newlib-1.0.dist-info/METADATA", "wave.py"}
    assert engine_package.fingerprint() == engine_package.BASE["fingerprint"]

    # What can't come this way stops the update being made, by name, instead of reaching an app that can't run it.
    (tmp_path / "requirements.in").write_text("aiohttp>=3.15\n")
    with pytest.raises(engine_package.CantTravel, match="aiohttp 3.15 or newer and the app has 3.14.3"):
        engine_package.carried()
    (tmp_path / "requirements.in").write_text("")
    monkeypatch.setattr(engine_package, "imports", lambda: ["aiohttp", "a_library_nobody_added"])
    with pytest.raises(engine_package.CantTravel, match="a_library_nobody_added"):
        engine_package.carried()
    monkeypatch.setattr(engine_package, "fetch", lambda lines, into: [(into / "newlib").mkdir(parents=True), (into / "newlib" / "fast.so").write_text("x")])
    with pytest.raises(engine_package.CantTravel, match="newlib has a compiled part"):
        engine_package.carried()


def test_the_engine_finds_what_an_update_brought_after_what_the_app_has(tmp_path):
    import shutil
    import subprocess
    shutil.copy(ROOT / "bot.py", tmp_path / "bot.py")
    (tmp_path / "libs").mkdir()
    (tmp_path / "libs" / "brought.py").write_text("")
    (tmp_path / "libs" / "json.py").write_text("raise SystemExit('the app has its own json')")
    (tmp_path / "ken_mcp.py").write_text("import sys, json, brought\ndef main(): print(brought.__file__, sys.path[-1])")
    r = subprocess.run([sys.executable, str(tmp_path / "bot.py"), "--ken-mcp"], capture_output=True, text=True, timeout=60)
    assert r.stdout.split() == [str(tmp_path / "libs" / "brought.py"), str(tmp_path / "libs")], r.stderr[-300:]


def test_a_start_says_it_is_alive_before_checking_an_update(tmp_path):
    """The app starts over an engine it can't find after 15 seconds, by the pid in engine.lock: the launcher writes
    its own there first, so a check of a new update isn't cut off. Never over a running engine's."""
    import fcntl
    home = tmp_path / ".ken"
    home.mkdir()
    launch.here(home)
    assert (home / "engine.lock").read_text() == str(os.getpid())
    (home / "engine.lock").write_text("4242")
    with open(home / "engine.lock", "a+") as running:  # an engine holds it
        fcntl.flock(running, fcntl.LOCK_EX | fcntl.LOCK_NB)
        launch.here(home)
        assert (home / "engine.lock").read_text() == "4242"
    launch.here(tmp_path / "nowhere")  # no home yet: nothing, and no error
