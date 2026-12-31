"""Move the stable track of engine updates (engine_updates.py): the version every Mac app on stable runs, and
every hosted Ken on stable (hosted_track.py: it checks out the commit the same file names).

    python desktop/engine_track.py show       what beta and stable name now, and what an undo would go back to
    python desktop/engine_track.py everyone   push to everyone: stable names the version beta has now
    python desktop/engine_track.py undo       stable names the version it had before the last push

Nothing is built or signed here. Beta gets a signed package from every change that passes on main (the Engine update
workflow); stable is only a small file, stable.json, that names one of those packages, and apps on stable run what it
names. Pushing to everyone copies beta's package and file over as they are; the file stable had is kept as before.json,
and the undo puts it back. One step back is kept: after an undo there is nothing more to undo until the next push.

Needs the gh command, signed in with write access to the repository."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path

REPO = "prasann16/kencomputer"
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
    return "\n".join(lines)


def everyone(beta, stable) -> str:
    """Stable names the version beta has now. The file last, so an app never reads of a package that isn't there."""
    new = pointer(beta.get("beta.json"), "beta")
    if new is None:
        raise SystemExit("beta has no version yet; nothing was changed.")
    stable.make()
    now = pointer(stable.get("stable.json"), "stable")
    if now and now["serial"] == new["serial"]:
        return f"Everyone already has {new['serial']}; nothing was changed."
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
    return f"Stable now names {new['serial']}" + (f" (was {now['serial']}; undo goes back to it)." if now else ".") + " Apps take it within the hour."


def undo(stable) -> str:
    """Stable names the version it had before the last push again."""
    before = pointer(stable.get("before.json"), "the undo")
    if before is None:
        raise SystemExit("There is no version before this one to go back to; nothing was changed.")
    now = pointer(stable.get("stable.json"), "stable")
    package(stable, before, "the undo")
    stable.put("stable.json", json.dumps(before, indent=1).encode())
    stable.remove("before.json")
    tidy(stable)
    return f"Stable is back on {before['serial']}" + (f" (was {now['serial']})." if now else ".") + " Apps go back within the hour."


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("what", choices=("show", "everyone", "undo"))
    ap.add_argument("--repo", default=REPO)
    ap.add_argument("--beta", default="engine-beta", help="the release beta's packages are on")
    ap.add_argument("--stable", default="engine-stable", help="the release stable's are on")
    a = ap.parse_args()
    beta_release, stable_release = Release(a.repo, a.beta), Release(a.repo, a.stable)
    print(show(beta_release, stable_release) if a.what == "show" else everyone(beta_release, stable_release) if a.what == "everyone" else undo(stable_release))
