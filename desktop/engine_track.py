"""Move the stable track of engine updates (engine_updates.py): the version every Mac app on stable runs, and
every hosted Ken on stable (hosted_track.py: it checks out the commit the same file names).

    python desktop/engine_track.py show       what beta and stable name now, what is waiting, what an undo would go back to
    python desktop/engine_track.py everyone   push to everyone now: stable names the version beta has now
    python desktop/engine_track.py undo       stable names the version it had before the last push, and beta is held
    python desktop/engine_track.py hold       what is on beta now stays on beta: it does not go to everyone by itself
    python desktop/engine_track.py release    take the hold off
    python desktop/engine_track.py auto       what the Engine update workflow runs every hour, see below

Nothing is built or signed here. Beta gets a signed package from every change that passes on main (the Engine update
workflow); stable is only a small file, stable.json, that names one of those packages, and apps on stable run what it
names. Pushing to everyone copies beta's package and file over as they are; the file stable had is kept as before.json,
and the undo puts it back. One step back is kept: after an undo there is nothing more to undo until the next push.

A version goes to everyone by itself once it has been on beta for three days. The workflow leaves each version's small
file on beta under its own name (1017.json); the time GitHub says that file was put there is when its wait started.
Every hour `auto` takes the newest version whose three days are over and pushes it the same way `everyone` does. Each
version has its own clock: a version younger than three days never goes by itself, and a newer one landing does not
start an older one's wait again. The older one still goes when its own three days are over, the newer one three days
after it landed. A hold (hold.json on beta, naming the version beta had then) keeps that version and everything before
it on beta; a newer version is not held and gets its own three days.

Claude Code and Codex go the same way. Beta names the newest of each that passed its check (runtimes.json on beta,
desktop/runtime_pins.py); a push to everyone copies that file to stable with the version. By itself (auto) only once
the file has had its own three days on beta, and never while anything is held.

Needs the gh command, signed in with write access to the repository."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path

REPO = "prasann16/kencomputer"
WAIT = 72.0  # hours (three days) a version is on beta before it goes to everyone by itself
ABOUT = {"engine-beta": ("Engine updates (beta)", "Ken's engine and pages for Mac apps on beta updates."),
         "engine-stable": ("Engine updates", "Ken's engine and pages for released Mac apps.")}


class Release:
    """One GitHub release and the files on it, through gh."""

    def __init__(self, repo: str, tag: str):
        self.repo, self.tag = repo, tag

    def _gh(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(["gh", "release", *args, "-R", self.repo], check=check, capture_output=True, text=True)

    def make(self) -> None:
        if self._gh("view", self.tag, check=False).returncode != 0:
            title, notes = ABOUT.get(self.tag, (self.tag, "Engine updates."))
            self._gh("create", self.tag, "--prerelease", "--latest=false", "--title", title,
                     "--notes", notes + " The app fetches these by itself; nothing here is for downloading by hand.")

    def names(self) -> list[str]:
        r = self._gh("view", self.tag, "--json", "assets", "--jq", ".assets[].name", check=False)
        return r.stdout.split() if r.returncode == 0 else []

    def since(self) -> dict[str, datetime.datetime]:
        """When each file was put here, as GitHub recorded it."""
        r = self._gh("view", self.tag, "--json", "assets", check=False)
        return {a["name"]: datetime.datetime.fromisoformat(a["createdAt"].replace("Z", "+00:00"))
                for a in (json.loads(r.stdout)["assets"] if r.returncode == 0 else [])}

    def get(self, name: str) -> bytes | None:
        if name not in self.names():
            return None
        with tempfile.TemporaryDirectory() as tmp:
            self._gh("download", self.tag, "--pattern", name, "--dir", tmp)
            return (Path(tmp) / name).read_bytes()

    def put(self, name: str, data: bytes) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / name).write_bytes(data)
            self._gh("upload", self.tag, str(Path(tmp) / name), "--clobber")

    def remove(self, name: str) -> None:
        self._gh("delete-asset", self.tag, name, "--yes")


def pointer(data: bytes | None, what: str) -> dict | None:
    """The small file that names a version, checked: {"serial", "file", "sha256", …}. None when there isn't one."""
    if data is None:
        return None
    found = json.loads(data)
    if not (isinstance(found.get("serial"), int) and re.fullmatch(r"\d+\.tar\.gz", str(found.get("file", "")))
            and re.fullmatch(r"[0-9a-f]{64}", str(found.get("sha256", "")))):
        raise SystemExit(f"{what} doesn't name a version properly; nothing was changed.")
    return found


def package(release, named: dict, what: str) -> bytes:
    """The package a pointer names, as it was published; never anything else."""
    data = release.get(named["file"])
    if data is None:
        raise SystemExit(f"{what} names {named['file']}, which isn't there; nothing was changed.")
    if hashlib.sha256(data).hexdigest() != named["sha256"]:
        raise SystemExit(f"{named['file']} isn't the package {what} names; nothing was changed.")
    return data


def tidy(stable) -> None:
    """Keep the package stable names and the one an undo would go back to; older ones go."""
    keep = {p["file"] for p in (pointer(stable.get("stable.json"), "stable"), pointer(stable.get("before.json"), "the undo")) if p}
    for name in stable.names():
        if re.fullmatch(r"\d+\.tar\.gz", name) and name not in keep:
            stable.remove(name)


def show(beta, stable) -> str:
    lines = []
    for what, release, name in (("beta", beta, "beta.json"), ("stable (everyone)", stable, "stable.json"), ("undo would go back to", stable, "before.json")):
        found = pointer(release.get(name), what)
        lines.append(f"{what}: {found['serial'] if found else 'nothing'}" + (f"  ({'; '.join(found.get('notes') or [])})" if found and found.get("notes") else ""))
    return "\n".join(lines + [waiting(beta, stable)[1]])


def held(beta) -> int:
    """The version a hold keeps on beta, with everything before it; 0 when nothing is held."""
    found = json.loads(beta.get("hold.json") or b"{}").get("serial", 0)
    return found if isinstance(found, int) else 0


def waiting(beta, stable, now: datetime.datetime | None = None, after: float = WAIT) -> tuple[int, str]:
    """The newest version that has had its three days on beta and may go to everyone (0 when none), and that in words."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    has = (pointer(stable.get("stable.json"), "stable") or {"serial": 0})["serial"]
    hold = held(beta)
    ages = {int(name[:-5]): (now - put).total_seconds() / 3600 for name, put in beta.since().items() if re.fullmatch(r"\d+\.json", name)}
    ages = {serial: age for serial, age in ages.items() if serial > has}
    ready = max((serial for serial, age in ages.items() if serial > hold and age >= after), default=0)
    lines = [f"{serial}: held on beta; it does not go to everyone by itself" if serial <= hold
             else f"{serial}: on beta {age:.1f} hours; ready to go to everyone" if serial == ready
             else f"{serial}: on beta {age:.1f} hours; a newer one goes instead" if serial < ready
             else f"{serial}: on beta {age:.1f} hours; goes to everyone by itself in {after - age:.1f} hours"
             for serial, age in sorted(ages.items())]
    return ready, "\n".join(lines) or "Nothing on beta is waiting to go to everyone."


def auto(beta, stable, now: datetime.datetime | None = None, after: float = WAIT) -> str:
    """Once an hour: the newest version that has been on beta for three days goes to everyone; what is past leaves beta."""
    ready, said = waiting(beta, stable, now, after)
    if ready:
        new = pointer(beta.get(f"{ready}.json"), f"{ready}.json")
        if new["serial"] != ready:
            raise SystemExit(f"{ready}.json names {new['serial']}; nothing was changed.")
        old_enough = (now or datetime.datetime.now(datetime.timezone.utc)) - beta.since().get(RUNTIMES, datetime.datetime.max.replace(
            tzinfo=datetime.timezone.utc)) >= datetime.timedelta(hours=after)
        said += "\n" + everyone(beta, stable, new, with_runtimes=old_enough and not held(beta))
    # Beta keeps what has not gone to everyone yet, and its newest two packages; the rest goes.
    has = (pointer(stable.get("stable.json"), "stable") or {"serial": 0})["serial"]
    names = beta.names()
    newest = sorted(int(n[:-7]) for n in names if re.fullmatch(r"\d+\.tar\.gz", n))[-2:]
    for name in names:
        if re.fullmatch(r"\d+\.(tar\.gz|json)", name) and int(name.split(".")[0]) <= has and int(name.split(".")[0]) not in newest:
            beta.remove(name)
    return said


def hold(beta) -> str:
    """What beta has now, and everything before it, stays on beta until released. A newer version is not held."""
    new = pointer(beta.get("beta.json"), "beta")
    if new is None:
        raise SystemExit("beta has no version yet; nothing was changed.")
    beta.put("hold.json", json.dumps({"serial": new["serial"]}).encode())
    return f"Held: {new['serial']} and anything before it stay on beta. A newer version goes to everyone three days after it lands."


def release(beta) -> str:
    """Take the hold off: what was held goes to everyone at the next hourly look, if it has had its three days."""
    if not held(beta):
        return "Nothing was held; nothing was changed."
    was = held(beta)
    beta.remove("hold.json")
    return f"Released: {was} goes to everyone by itself once it has been on beta for three days."


RUNTIMES = "runtimes.json"


def runtimes(beta, stable) -> str:
    """Stable names the Claude Code and Codex beta names."""
    data = beta.get(RUNTIMES)
    if data is None or data == stable.get(RUNTIMES):
        return ""
    stable.put(RUNTIMES, data)
    return " Claude Code and Codex: " + ", ".join(f"{name} {pin.get('version')}" for name, pin in sorted(json.loads(data).items())) + "."


def everyone(beta, stable, new: dict | None = None, with_runtimes: bool = True) -> str:
    """Stable names the version beta has now, or the one given (one of beta's that has had its three days). The file last,
    so an app never reads of a package that isn't there."""
    new = new or pointer(beta.get("beta.json"), "beta")
    if new is None:
        raise SystemExit("beta has no version yet; nothing was changed.")
    stable.make()
    now = pointer(stable.get("stable.json"), "stable")
    if now and now["serial"] == new["serial"]:
        return f"Everyone already has {new['serial']}" + ((with_runtimes and runtimes(beta, stable)) or "; nothing was changed.")
    data = package(beta, new, "beta")
    if now:
        package(stable, now, "stable")  # the undo has to have something real to go back to
    stable.put(new["file"], data)
    if now:
        stable.put("before.json", json.dumps(now, indent=1).encode())
    elif "before.json" in stable.names():
        stable.remove("before.json")
    stable.put("stable.json", json.dumps(new, indent=1).encode())
    tidy(stable)
    return (f"Stable now names {new['serial']}" + (f" (was {now['serial']}; undo goes back to it)." if now else ".") + " Apps take it within the hour."
            + (runtimes(beta, stable) if with_runtimes else ""))


def undo(stable, beta=None) -> str:
    """Stable names the version it had before the last push again. What beta has is held, or the hourly look would
    send the undone version straight back out."""
    before = pointer(stable.get("before.json"), "the undo")
    if before is None:
        raise SystemExit("There is no version before this one to go back to; nothing was changed.")
    now = pointer(stable.get("stable.json"), "stable")
    package(stable, before, "the undo")
    stable.put("stable.json", json.dumps(before, indent=1).encode())
    stable.remove("before.json")
    tidy(stable)
    said = f"Stable is back on {before['serial']}" + (f" (was {now['serial']})." if now else ".") + " Apps go back within the hour."
    return said + ("\n" + hold(beta) if beta is not None and pointer(beta.get("beta.json"), "beta") else "")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("what", choices=("show", "everyone", "undo", "hold", "release", "auto"))
    ap.add_argument("--repo", default=REPO)
    ap.add_argument("--beta", default="engine-beta", help="the release beta's packages are on")
    ap.add_argument("--stable", default="engine-stable", help="the release stable's are on")
    ap.add_argument("--after", type=float, default=WAIT, help="auto: hours on beta before a version goes to everyone")
    a = ap.parse_args()
    beta_release, stable_release = Release(a.repo, a.beta), Release(a.repo, a.stable)
    print({"show": lambda: show(beta_release, stable_release), "everyone": lambda: everyone(beta_release, stable_release),
           "undo": lambda: undo(stable_release, beta_release), "hold": lambda: hold(beta_release),
           "release": lambda: release(beta_release), "auto": lambda: auto(beta_release, stable_release, after=a.after)}[a.what]())
