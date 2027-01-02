"""The Mac app gets Claude Code and Codex from this computer or a one-time download (runtimes.py)."""
import json
import sys
from pathlib import Path

import pytest

import runtimes

mac_only = pytest.mark.skipif(sys.platform == "win32", reason="the Mac app's runtimes; fake programs are shell scripts")


def test_terminal_install_needs_nothing(tmp_path, monkeypatch):
    # pip ships both, so nothing is ever found or downloaded.
    monkeypatch.setattr(runtimes, "PINS", tmp_path / "none.json")
    assert not runtimes.missing("claude") and not runtimes.missing("codex")
    assert runtimes.codex_bin() is None


def test_version_rules():
    assert runtimes._version("2.1.300 (Claude Code)") == (2, 1, 300)
    assert runtimes._version("codex-cli 0.163.0") == (0, 163, 0)
    # Claude Code: the user's own copy if it's at least as new.
    assert runtimes._good_enough("claude", (2, 1, 310), (2, 1, 300))
    assert not runtimes._good_enough("claude", (2, 1, 200), (2, 1, 300))
    # Codex: the same minor version only.
    assert runtimes._good_enough("codex", (0, 163, 2), (0, 163, 0))
    assert not runtimes._good_enough("codex", (0, 164, 0), (0, 163, 0))


@mac_only
def test_remembers_a_copy_only_for_the_same_version(tmp_path, monkeypatch):
    pins = tmp_path / "runtimes.json"
    pins.write_text(json.dumps({"codex": {"version": "0.163.0", "url": "", "sha256": ""}}))
    monkeypatch.setattr(runtimes, "PINS", pins)
    monkeypatch.setattr(runtimes, "_pip_has", lambda name: False)
    monkeypatch.setattr(runtimes, "_chosen", {})
    monkeypatch.setenv("KEN_HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.delenv("CODEX_BIN", raising=False)
    codex = tmp_path / "bin" / "codex"
    codex.parent.mkdir()
    codex.write_text("#!/bin/sh\n")
    (tmp_path / "runtimes").mkdir()
    (tmp_path / "runtimes" / "codex.path").write_text(f"{codex}\n0.162.0")
    runtimes.setup()
    assert runtimes.missing("codex")  # checked against an older Ken's Codex: look again
    (tmp_path / "runtimes" / "codex.path").write_text(f"{codex}\n0.163.0")
    runtimes.setup()
    assert not runtimes.missing("codex") and runtimes.codex_bin() == str(codex)


async def test_failed_download_shows_and_try_again_works(tmp_path, monkeypatch):
    pins = tmp_path / "runtimes.json"
    pins.write_text(json.dumps({"claude": {"version": "2.1.300", "url": "", "sha256": ""}}))
    monkeypatch.setattr(runtimes, "PINS", pins)
    monkeypatch.setattr(runtimes, "_pip_has", lambda name: False)
    monkeypatch.setattr(runtimes, "_chosen", {})
    monkeypatch.setattr(runtimes, "_state", {})
    monkeypatch.setattr(runtimes, "_on_this_computer", lambda name, version: None)
    monkeypatch.setenv("KEN_HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    def offline(name, pin):
        raise OSError("no internet")
    monkeypatch.setattr(runtimes, "_download", offline)
    await runtimes.update(["claude"])  # signed in: get it at start, quietly
    assert runtimes.status() == {"claude": {"error": "Couldn’t download Claude. Check the internet and try again."}}

    claude = tmp_path / "claude"
    claude.write_text("#!/bin/sh\n")
    monkeypatch.setattr(runtimes, "_download", lambda name, pin: str(claude))
    await runtimes.ensure("claude")  # Try again
    assert runtimes.status() == {} and not runtimes.missing("claude")


@mac_only
def test_old_claude_code_on_the_mac_is_not_used(tmp_path, monkeypatch):
    # v0.1.37 compared Claude Code 2.0.28 with the SDK's 0.2.167, used it, and got a retired model (404).
    pins = tmp_path / "runtimes.json"
    pins.write_text(json.dumps({"claude": {"version": "0.2.167", "runs": "2.1.300", "url": "", "sha256": ""}}))
    monkeypatch.setattr(runtimes, "PINS", pins)
    monkeypatch.setattr(runtimes, "_pip_has", lambda name: False)
    monkeypatch.setattr(runtimes, "_chosen", {})
    monkeypatch.setattr(runtimes, "PLACES", [])
    monkeypatch.setenv("KEN_HOME", str(tmp_path))
    old = tmp_path / "bin" / "claude"
    old.parent.mkdir()
    old.write_text("#!/bin/sh\necho '2.0.28 (Claude Code)'\n")
    old.chmod(0o755)
    monkeypatch.setenv("PATH", f"{old.parent}:/usr/bin:/bin")
    (tmp_path / "runtimes").mkdir()
    (tmp_path / "runtimes" / "claude.path").write_text(f"{old}\n0.2.167")  # what v0.1.37 remembered
    runtimes.setup()
    assert runtimes.missing("claude")
    assert runtimes._on_this_computer("claude", runtimes._runs(runtimes._pins()["claude"])) is None
    old.write_text("#!/bin/sh\necho '2.1.301 (Claude Code)'\n")
    assert runtimes._on_this_computer("claude", "2.1.300") == str(old)


@mac_only
def test_the_newest_copy_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(runtimes, "PLACES", [])
    folders = []
    for i, v in enumerate(["2.1.300", "2.1.318", "2.0.28"]):
        f = tmp_path / str(i)
        f.mkdir()
        (f / "claude").write_text(f"#!/bin/sh\necho '{v} (Claude Code)'\n")
        (f / "claude").chmod(0o755)
        folders.append(str(f))
    monkeypatch.setenv("PATH", ":".join(folders))
    assert runtimes._on_this_computer("claude", "2.1.300") == str(tmp_path / "1" / "claude")


# ---- newer versions without a new app: the track names them, and the one that worked stays until they pass

def wheel(name, version, machine=None):
    import platform
    file = f"{runtimes.WHEELS[name]}{version}-py3-none-macosx_11_0_{machine or platform.machine()}.whl"
    return {machine or platform.machine(): {"url": f"{runtimes.PYPI}ab/cd/{file}", "sha256": "0" * 64}}


def program(home, name, version):
    path = home / "runtimes" / f"{name}-{version}" / runtimes.INSIDE[name][0]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return str(path)


@pytest.fixture
def app(tmp_path, monkeypatch):
    """A Mac app built with Codex 0.163.0, which it has downloaded and used."""
    pins = tmp_path / "runtimes.json"
    pins.write_text(json.dumps({"codex": {"version": "0.163.0", "runs": "0.163.0", "url": "", "sha256": ""}}))
    monkeypatch.setattr(runtimes, "PINS", pins)
    monkeypatch.setattr(runtimes, "_pip_has", lambda name: False)
    monkeypatch.setattr(runtimes, "_chosen", {})
    monkeypatch.setattr(runtimes, "_state", {})
    monkeypatch.setattr(runtimes, "_behind", set())
    monkeypatch.setattr(runtimes, "_locks", {})
    monkeypatch.setattr(runtimes, "PLACES", [])
    monkeypatch.setenv("KEN_HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.delenv("CODEX_BIN", raising=False)
    program(tmp_path, "codex", "0.163.0")
    return tmp_path


def names(home, pins):
    (home / "runtimes" / runtimes.NAMED).write_text(json.dumps(pins))


def test_the_track_names_a_newer_version(app):
    assert runtimes._pins()["codex"]["version"] == "0.163.0"
    names(app, {"codex": {"version": "0.180.0", "runs": "0.180.0", "wheels": wheel("codex", "0.180.0")}})
    assert runtimes._pins()["codex"] == {"version": "0.180.0", "runs": "0.180.0", **wheel("codex", "0.180.0").popitem()[1]}
    # Never one older than this Ken was built with, for another kind of computer, or from anywhere but PyPI's own
    # files for that program: then it's the one Ken was built with.
    for odd in ({"version": "0.150.0", "runs": "0.150.0", "wheels": wheel("codex", "0.150.0")},
                {"version": "0.180.0", "runs": "0.180.0", "wheels": wheel("codex", "0.180.0", "riscv")},
                {"version": "0.180.0", "runs": "0.180.0", "wheels": wheel("claude", "0.180.0")},
                {"version": "0.180.0", "runs": "0.180.0", "wheels": {k: {**v, "url": "https://example.com/" + v["url"].rpartition("/")[2]}
                                                                    for k, v in wheel("codex", "0.180.0").items()}},
                {"version": "0.180.0"}, "0.180.0"):
        names(app, {"codex": odd})
        assert runtimes._pins()["codex"]["version"] == "0.163.0", odd
    (app / "runtimes" / runtimes.NAMED).write_text("not json")
    assert runtimes._pins()["codex"]["version"] == "0.163.0"


@mac_only
async def test_the_one_that_worked_stays_until_the_new_one_passes(app, monkeypatch):
    old = str(app / "runtimes" / "codex-0.163.0" / runtimes.INSIDE["codex"][0])
    names(app, {"codex": {"version": "0.180.0", "runs": "0.180.0", "wheels": wheel("codex", "0.180.0")}})
    runtimes.setup()
    assert not runtimes.missing("codex") and runtimes.codex_bin() == old  # a message now is answered with it
    await runtimes.ensure("codex")  # and doesn't wait for a download
    assert runtimes.codex_bin() == old

    checked = []

    async def passes(name, path):
        checked.append(path)
        assert runtimes.codex_bin() == old  # still the old one while the new one is tried
    monkeypatch.setattr(runtimes, "check", passes)
    monkeypatch.setattr(runtimes, "_download", lambda name, pin, show=True: program(app, name, pin["version"]))
    await runtimes.update()
    new = str(app / "runtimes" / "codex-0.180.0" / runtimes.INSIDE["codex"][0])
    assert checked == [new] and runtimes.codex_bin() == new and runtimes.status() == {}
    assert Path(old).is_file()  # something may still be running it
    runtimes._chosen.clear()
    runtimes.setup()  # the next start
    assert runtimes.codex_bin() == new and not Path(old).exists()


@mac_only
async def test_a_new_one_that_does_not_answer_is_dropped(app, monkeypatch):
    old = str(app / "runtimes" / "codex-0.163.0" / runtimes.INSIDE["codex"][0])
    names(app, {"codex": {"version": "0.180.0", "runs": "0.180.0", "wheels": wheel("codex", "0.180.0")}})
    runtimes.setup()
    downloads = []

    def download(name, pin, show=True):
        downloads.append(pin["version"])
        return program(app, name, pin["version"])

    async def broken(name, path):
        raise RuntimeError("it started but listed no models")
    monkeypatch.setattr(runtimes, "_download", download)
    monkeypatch.setattr(runtimes, "check", broken)
    await runtimes.update()
    assert runtimes.codex_bin() == old and not (app / "runtimes" / "codex-0.180.0").exists()
    for _ in range(2):  # not tried again, at the next look or the next start
        runtimes._chosen.clear()
        runtimes.setup()
        await runtimes.update()
        assert runtimes.codex_bin() == old and Path(old).is_file() and downloads == ["0.180.0"]
    # The release after it is tried.
    names(app, {"codex": {"version": "0.181.0", "runs": "0.181.0", "wheels": wheel("codex", "0.181.0")}})

    async def passes(name, path):
        pass
    monkeypatch.setattr(runtimes, "check", passes)
    runtimes.setup()
    await runtimes.update()
    assert downloads == ["0.180.0", "0.181.0"] and "codex-0.181.0" in runtimes.codex_bin()


@mac_only
async def test_no_internet_for_the_new_one_changes_nothing(app, monkeypatch):
    old = str(app / "runtimes" / "codex-0.163.0" / runtimes.INSIDE["codex"][0])
    names(app, {"codex": {"version": "0.180.0", "runs": "0.180.0", "wheels": wheel("codex", "0.180.0")}})
    runtimes.setup()

    def offline(name, pin, show=True):
        raise OSError("no internet")
    monkeypatch.setattr(runtimes, "_download", offline)
    await runtimes.update()
    assert runtimes.codex_bin() == old and runtimes.status() == {} and runtimes._failed("codex") == ""
    assert "codex" in runtimes._behind  # tried again at the next look


@mac_only
def test_a_download_older_than_this_ken_was_built_with_is_not_used(app):
    (app / "runtimes.json").write_text(json.dumps({"codex": {"version": "0.170.0", "runs": "0.170.0", "url": "", "sha256": ""}}))
    runtimes.setup()  # a new app, built with a newer Codex than the one downloaded here
    assert runtimes.missing("codex") and not (app / "runtimes" / "codex-0.163.0").exists()


def test_looking_at_what_the_track_names(app, monkeypatch):
    import urllib.error

    import engine_updates
    asked, answer = [], {}

    def get(url, limit):
        asked.append(url)
        if isinstance(answer["is"], Exception):
            raise answer["is"]
        return answer["is"]
    monkeypatch.setattr(engine_updates, "_get", get)
    (app / "engine").mkdir()
    (app / "engine" / "track").write_text("beta\n")
    answer["is"] = json.dumps({"codex": {"version": "0.180.0", "runs": "0.180.0", "wheels": wheel("codex", "0.180.0")}}).encode()
    assert runtimes.look() and "/engine-beta/runtimes.json?at=" in asked[-1]
    assert runtimes._pins()["codex"]["version"] == "0.180.0"
    assert not runtimes.look()  # the same as before
    answer["is"] = OSError("no internet")
    with pytest.raises(OSError):
        runtimes.look()
    assert runtimes._pins()["codex"]["version"] == "0.180.0"
    (app / "engine" / "track").write_text("stable\n")
    answer["is"] = urllib.error.HTTPError("", 404, "Not Found", {}, None)  # stable names none yet
    assert runtimes.look() and "/engine-stable/runtimes.json?at=" in asked[-1]
    assert runtimes._pins()["codex"]["version"] == "0.163.0"


@mac_only
def test_kens_own_download_is_not_a_copy_on_this_computer(app, monkeypatch):
    # The one in use is on PATH (that's how the Claude SDK finds it): it must not be found there as theirs.
    own = Path(program(app, "codex", "0.180.0"))
    own.write_text("#!/bin/sh\necho 'codex-cli 0.180.0'\n")
    monkeypatch.setenv("PATH", f"{own.parent}:/usr/bin:/bin")
    assert runtimes._on_this_computer("codex", "0.180.0") is None
