"""Pushing an engine update to everyone and undoing it (desktop/engine_track.py), against releases kept in memory."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
import engine_track  # noqa: E402


class Shelf:
    def __init__(self, files=None):
        self.files, self.puts = dict(files or {}), []

    def make(self): pass
    def names(self): return list(self.files)
    def get(self, name): return self.files.get(name)
    def remove(self, name): del self.files[name]

    def put(self, name, data):
        self.files[name] = data
        self.puts.append(name)


def version(serial):
    data = f"package {serial}".encode()
    return {"serial": serial, "file": f"{serial}.tar.gz", "sha256": hashlib.sha256(data).hexdigest(), "notes": [f"change {serial}"]}, data


def beta_with(serial, shelf=None):
    named, data = version(serial)
    shelf = shelf or Shelf()
    shelf.files.update({"beta.json": json.dumps(named).encode(), named["file"]: data})
    return shelf


def named(shelf, name="stable.json"):
    return json.loads(shelf.files[name])["serial"] if name in shelf.files else None


def test_push_to_everyone_then_undo_then_push_again():
    beta, stable = beta_with(1011), Shelf()
    assert "1011" in engine_track.everyone(beta, stable)
    assert named(stable) == 1011 and "before.json" not in stable.files and stable.puts[-1] == "stable.json"
    assert json.loads(stable.files["stable.json"]) == json.loads(beta.files["beta.json"])  # the same version, not a new one
    assert stable.files["1011.tar.gz"] == beta.files["1011.tar.gz"]
    with pytest.raises(SystemExit, match="no version before"):
        engine_track.undo(stable)

    beta_with(1012, beta)
    stable.puts.clear()
    engine_track.everyone(beta, stable)
    assert named(stable) == 1012 and named(stable, "before.json") == 1011
    assert stable.puts == ["1012.tar.gz", "before.json", "stable.json"]  # the small file that apps read comes last
    assert {"1011.tar.gz", "1012.tar.gz"} <= set(stable.files)
    assert "nothing was changed" in engine_track.everyone(beta, stable) and named(stable, "before.json") == 1011  # twice is once

    assert "back on 1011" in engine_track.undo(stable)
    assert named(stable) == 1011 and "before.json" not in stable.files and "1012.tar.gz" not in stable.files
    assert stable.files["1011.tar.gz"] == version(1011)[1]
    with pytest.raises(SystemExit, match="no version before"):  # one step back, never a flip back to the bad one
        engine_track.undo(stable)
    assert named(stable) == 1011

    beta_with(1013, beta)
    engine_track.everyone(beta, stable)
    engine_track.everyone(beta_with(1014, beta), stable)
    assert named(stable) == 1014 and named(stable, "before.json") == 1013
    assert sorted(n for n in stable.files if n.endswith(".tar.gz")) == ["1013.tar.gz", "1014.tar.gz"]  # older ones go
    assert "beta: 1014" in engine_track.show(beta, stable) and "undo would go back to: 1013" in engine_track.show(beta, stable)


def test_nothing_moves_when_what_is_published_is_not_whole():
    beta, stable = beta_with(1012), Shelf()
    engine_track.everyone(beta_with(1011), stable)
    was = dict(stable.files)
    beta.files["1012.tar.gz"] = b"something else"
    with pytest.raises(SystemExit, match="isn't the package"):
        engine_track.everyone(beta, stable)
    del beta.files["1012.tar.gz"]
    with pytest.raises(SystemExit, match="isn't there"):
        engine_track.everyone(beta, stable)
    beta.files["beta.json"] = b'{"serial": "1012"}'
    with pytest.raises(SystemExit, match="doesn't name a version"):
        engine_track.everyone(beta, stable)
    with pytest.raises(SystemExit, match="no version yet"):
        engine_track.everyone(Shelf(), stable)
    assert stable.files == was

    engine_track.everyone(beta_with(1012), stable)
    del stable.files["1011.tar.gz"]  # the package to go back to went missing
    was = dict(stable.files)
    with pytest.raises(SystemExit, match="isn't there"):
        engine_track.undo(stable)
    assert stable.files == was and named(stable) == 1012
