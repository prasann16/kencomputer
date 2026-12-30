"""A hosted Ken (its own computer in the cloud) runs Ken from a git checkout, ~/.ken/app. Which version of it:
the one its track names, the same two tracks the Mac app's engine updates follow (engine_updates.py). Beta is every
change that reached main and passed its tests; stable is the beta version that was pushed to everyone
(desktop/engine_track.py everyone), and going back (undo) works the same way. Each track is one small file on GitHub
that names a version; the commit it was made from is in it, and that commit is what a hosted Ken checks out.

A computer follows stable unless ~/.ken/engine/track says beta, the file the Mac app's switch writes. A checkout
someone put on a branch of their own (to try a change) is left on that branch and pulled, as before.

Ken looks as it starts (at_start, the first thing bot.py does) and when nobody has used it for a while (bot.py
update_when_quiet), and so does its supervisor before starting it (deploy/agent37/ken-supervise). The checkout is kept on the commit itself, not on a branch, so nothing else moves
it: a supervisor from before this file still runs a plain `git pull`, which then changes nothing.

    python hosted_track.py <checkout>     move the checkout to the version its track names; says what it did"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import engine_updates

THIS = "hosted_track.py"  # a version without this file could never move again: it's never moved to


def _git(app: Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(app), *args], capture_output=True, text=True, timeout=timeout)


def head(app: Path) -> str:
    return _git(app, "rev-parse", "HEAD", timeout=10).stdout.strip()


def following(app: Path) -> bool:
    """Whether this checkout follows a track: on main, or already held on a commit. Not on a branch of someone's own."""
    on = _git(app, "symbolic-ref", "-q", "--short", "HEAD", timeout=10)
    return on.returncode == 1 or (on.returncode == 0 and on.stdout.strip() == "main")  # 1: on no branch


def named(home: Path) -> str:
    """The commit this computer's track names now; "" when GitHub didn't say."""
    track = engine_updates.track(home)
    # GitHub keeps answering with the file from before a push for some minutes, unless the address is one it hasn't
    # seen: so the time goes on the end, and a push reaches this computer at its very next look.
    url = engine_updates.FEED.format(channel=track) + f"{track}.json?at={int(time.time())}"
    try:
        if not url.startswith("https://"):
            raise ValueError("versions are only named over https")
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Ken"}), timeout=20) as r:
            rev = str(json.loads(r.read(1_000_000)).get("rev", ""))
    except Exception:
        return ""
    return rev if re.fullmatch(r"[0-9a-f]{40}", rev) else ""


def has(app: Path, rev: str) -> bool:
    """Whether a version is here to move to (fetching it if need be), and would itself keep following its track."""
    if _git(app, "cat-file", "-e", f"{rev}^{{commit}}").returncode != 0:
        _git(app, "fetch", "-q", "origin")
    return _git(app, "cat-file", "-e", f"{rev}:{THIS}").returncode == 0


def hold(app: Path) -> None:
    """Keep the checkout on the commit it's on, off any branch, so a plain `git pull` doesn't move it to main."""
    if _git(app, "symbolic-ref", "-q", "HEAD", timeout=10).returncode == 0:
        _git(app, "checkout", "-q", "--detach")


def move(app: Path, rev: str) -> bool:
    """Put the checkout on a version. Ken's own code only, never their data; whatever was edited here is replaced,
    as the supervisor always did. False (and nothing changed) when the version can't be moved to."""
    if not rev or not has(app, rev):
        return False
    _git(app, "checkout", "-q", "--force", "--detach", rev)
    return head(app) == rev


def follow(app: Path, home: Path) -> str:
    """Move the checkout to the version its track names; one line saying what happened."""
    was, rev = head(app), named(home)
    hold(app)
    track = engine_updates.track(home)
    if not rev:
        return f"{track}: GitHub didn't say which version; staying on {was[:8]}"
    if rev == was:
        return f"{track}: on {was[:8]}, the version it names"
    if move(app, rev):
        return f"{track}: {was[:8]} -> {rev[:8]}"
    return f"{track} names {rev[:8]}, which can't be moved to from here; staying on {was[:8]}"


def hosted() -> bool:
    """Whether this Ken is one a website hosts (the same test as bot.py host_site) and updates itself."""
    url = os.environ.get("KEN_KEEPALIVE_URL", "")
    return url.startswith("https://") and "/box/" in url and not os.environ.get("KEN_NO_AUTOUPDATE")


def at_start() -> None:
    """Ken is starting. A supervisor that knows about tracks has already put the checkout on the right version and
    nothing happens here. One from before them ran a plain `git pull`: Ken moves its own checkout and exits, and the
    supervisor starts the version that's there now (after installing its Python packages). Never a reason not to
    start: whatever goes wrong, Ken starts the version that's here."""
    if not hosted():
        return
    home = Path(os.environ.get("KEN_HOME") or Path.home() / ".ken")
    app = home / "app"
    try:
        if not following(app):
            return
        was = head(app)
        print("update: " + follow(app, home), flush=True)
        moved = bool(was) and head(app) != was
    except Exception as e:
        print(f"update: couldn't look at this computer's track ({e!r}); starting the version that's here", flush=True)
        return
    if moved:
        sys.exit(0)


if __name__ == "__main__":
    checkout = Path(sys.argv[1])
    if not following(checkout):
        sys.exit(3)  # on a branch: the supervisor pulls it, as before
    print(follow(checkout, Path(os.environ.get("KEN_HOME") or Path.home() / ".ken")))
