"""Pushing an engine update to everyone and undoing it, and a version going by itself after three days on beta
(desktop/engine_track.py), against releases kept in memory."""
import datetime
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
import engine_track  # noqa: E402


class Shelf:
    def __init__(self, files=None):
        self.files, self.puts, self.put_at, self.clock = dict(files or {}), [], {}, NOON

    def make(self): pass
    def names(self): return list(self.files)
    def get(self, name): return self.files.get(name)
    def remove(self, name): del self.files[name]
    def since(self): return {name: self.put_at.get(name, NOON) for name in self.files}

    def put(self, name, data):
        self.files[name] = data
        self.puts.append(name)
        self.put_at[name] = self.clock


NOON = datetime.datetime(2026, 12, 30, 12, tzinfo=datetime.timezone.utc)


def hours(n):
    return NOON + datetime.timedelta(hours=n)


def lands(beta, serial, at):
    """What the workflow does when a change passes on main: the package, the file under its own name, then beta.json."""
    named, data = version(serial)
    beta.clock = hours(at)
    beta.put(named["file"], data)
    beta.put(f"{serial}.json", json.dumps(named).encode())
    beta.put("beta.json", json.dumps(named).encode())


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


def test_a_version_goes_to_everyone_by_itself_after_three_days_on_beta_and_never_sooner():
    beta, stable = Shelf(), Shelf()
    lands(beta, 1016, at=0)
    assert engine_track.WAIT == 72.0
    for early in (24, 48):  # a day, two days: not yet
        assert "Stable" not in engine_track.auto(beta, stable, now=hours(early)) and named(stable) is None
    assert "goes to everyone by itself in 0.5 hours" in engine_track.auto(beta, stable, now=hours(71.5))
    assert named(stable) is None  # 71 and a half hours is not three days
    assert "Stable now names 1016" in engine_track.auto(beta, stable, now=hours(72))
    assert named(stable) == 1016 and json.loads(stable.files["stable.json"]) == json.loads(beta.files["1016.json"])
    was = dict(stable.files)
    assert "Nothing on beta is waiting" in engine_track.auto(beta, stable, now=hours(80))  # once, not every hour
    assert stable.files == was


def test_a_newer_beta_does_not_ride_along_and_does_not_stop_the_older_one():
    beta, stable = Shelf(), Shelf()
    lands(beta, 1016, at=0)
    lands(beta, 1017, at=60)
    lands(beta, 1018, at=69)
    said = engine_track.auto(beta, stable, now=hours(75))  # 1016 goes on its own clock: the newer ones did not reset it
    assert named(stable) == 1016 and "1018: on beta 6.0 hours; goes to everyone by itself in 66.0 hours" in said
    assert {"1017.tar.gz", "1018.tar.gz", "1017.json", "1018.json"} <= set(beta.files)  # still waiting: kept
    engine_track.auto(beta, stable, now=hours(138))
    assert named(stable) == 1017 and named(stable, "before.json") == 1016
    engine_track.auto(beta, stable, now=hours(142.5))  # two had their three days since the last look: the newest of them goes
    assert named(stable) == 1018 and named(stable, "before.json") == 1017
    assert "1016.tar.gz" not in beta.files and "1016.json" not in beta.files  # what went to everyone leaves beta,
    assert {"1017.tar.gz", "1018.tar.gz", "beta.json"} <= set(beta.files)  # but for its newest two packages

    lands(beta, 1019, at=150)
    lands(beta, 1020, at=153)
    engine_track.auto(beta, stable, now=hours(228))  # both three days old: 1020 goes, 1019 is passed over
    assert named(stable) == 1020 and "a newer one goes instead" in engine_track.waiting(beta, Shelf(stable.files | {"stable.json": stable.files["before.json"]}), hours(228))[1]


def test_a_merge_every_night_never_holds_back_what_came_before():
    beta, stable = Shelf(), Shelf()
    for night in range(6):  # one new version a night, six nights running
        lands(beta, 1016 + night, at=24 * night)
    for look in range(0, 24 * 9):  # the hourly look, for nine days
        engine_track.auto(beta, stable, now=hours(look))
        due = [1016 + night for night in range(6) if look - 24 * night >= 72]
        assert named(stable) == (max(due) if due else None)  # each exactly three days after its own landing


def test_a_held_version_stays_on_beta_until_released_or_a_newer_one_has_its_own_three_days():
    beta, stable = Shelf(), Shelf()
    lands(beta, 1016, at=0)
    lands(beta, 1017, at=1)
    assert "Held: 1017" in engine_track.hold(beta)
    assert "held on beta" in engine_track.auto(beta, stable, now=hours(100)) and named(stable) is None  # 1016 neither
    assert "held on beta" in engine_track.show(beta, stable)

    assert "Released: 1017" in engine_track.release(beta)
    assert "nothing was changed" in engine_track.release(beta)
    engine_track.auto(beta, stable, now=hours(101))  # its three days were over already
    assert named(stable) == 1017

    lands(beta, 1018, at=102)
    engine_track.hold(beta)
    lands(beta, 1019, at=110)  # replaces the held one: not held, and its own three days start now
    assert "Stable" not in engine_track.auto(beta, stable, now=hours(181)) and named(stable) == 1017
    engine_track.auto(beta, stable, now=hours(182))
    assert named(stable) == 1019
    with pytest.raises(SystemExit, match="no version yet"):
        engine_track.hold(Shelf())


def test_push_now_does_not_wait_and_an_undo_is_not_sent_back_out_by_the_hourly_look():
    beta, stable = Shelf(), Shelf()
    lands(beta, 1016, at=0)
    engine_track.auto(beta, stable, now=hours(72))
    lands(beta, 1017, at=80)
    engine_track.hold(beta)
    assert "Stable now names 1017" in engine_track.everyone(beta, stable)  # hours old and held: his word still wins
    assert named(stable) == 1017

    said = engine_track.undo(stable, beta)
    assert named(stable) == 1016 and "Held: 1017" in said
    assert "Stable" not in engine_track.auto(beta, stable, now=hours(200)) and named(stable) == 1016
    lands(beta, 1018, at=200)  # the fix
    assert "Stable" not in engine_track.auto(beta, stable, now=hours(271)) and named(stable) == 1016
    engine_track.auto(beta, stable, now=hours(272))
    assert named(stable) == 1018


def test_a_file_under_the_wrong_name_moves_nothing():
    beta, stable = Shelf(), Shelf()
    lands(beta, 1016, at=0)
    beta.files["1016.json"] = json.dumps(version(1015)[0]).encode()
    with pytest.raises(SystemExit, match="names 1015"):
        engine_track.auto(beta, stable, now=hours(72))
    assert stable.files == {}


# ---- Claude Code and Codex go to everyone with a version (runtimes.json)

def test_a_push_to_everyone_takes_claude_code_and_codex_along():
    beta, stable = beta_with(1020), Shelf()
    beta.files["runtimes.json"] = json.dumps({"codex": {"version": "0.180.0"}, "claude": {"version": "0.2.205"}}).encode()
    said = engine_track.everyone(beta, stable)
    assert stable.files["runtimes.json"] == beta.files["runtimes.json"] and "claude 0.2.205, codex 0.180.0" in said
    beta.files["runtimes.json"] = json.dumps({"codex": {"version": "0.181.0"}}).encode()
    assert "codex 0.181.0" in engine_track.everyone(beta, stable)  # the same version again: only they move
    assert "nothing was changed" in engine_track.everyone(beta, stable)


def test_by_itself_they_wait_three_days_and_never_go_while_something_is_held():
    beta, stable = Shelf(), Shelf()
    lands(beta, 1020, 0)
    beta.clock = hours(60)
    beta.put("runtimes.json", b'{"codex": {"version": "0.180.0"}}')
    engine_track.auto(beta, stable, now=hours(73))  # 1020 has had its three days; they have had 13 hours
    assert named(stable) == 1020 and "runtimes.json" not in stable.files
    lands(beta, 1021, 74)
    engine_track.auto(beta, stable, now=hours(147))
    assert named(stable) == 1021 and stable.files["runtimes.json"] == b'{"codex": {"version": "0.180.0"}}'
    beta.clock = hours(148)
    beta.put("runtimes.json", b'{"codex": {"version": "0.181.0"}}')
    beta.put("hold.json", b'{"serial": 1021}')
    lands(beta, 1022, 149)  # landed after the hold, so it goes by itself; they stay
    engine_track.auto(beta, stable, now=hours(300))
    assert named(stable) == 1022 and b"0.180.0" in stable.files["runtimes.json"]
