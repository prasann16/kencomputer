"""Ken's workspace tidies itself only where it has to: on a Ken in the cloud, whose disk is small.

On a person's own computer nothing is ever deleted on a timer. Their projects live in Ken's workspace (engine.py,
Projects) with Ken's own notes and code, beside raw footage and renders that could go, and how long a file has sat
untouched says nothing about which is which: the first Mac app with a 7-day sweep deleted 15,000 files from a work
folder in one night, with no Trash. When the disk runs short there, Ken stops, looks at what is actually there and
asks with a list (usage.py); nothing goes without their yes. Two things are still cleared: Ken's scratch folder
(tmp), where it puts only what it would be fine losing, 7 days after a file last changed, and pieces of an upload that
never finished, after a day: nobody can open them. What is scratch is Ken's call when it makes the file (one line of
its instructions, bot.py), not a rule here about names, kinds or ages.

In the cloud, one rule: anything in Ken's workspace folders goes 7 days after it last changed. That's what people
attach (inbox), where Ken works (work), what it hands back (outbox) and each helper agent's files folder.

Never the brain (memory, soul, skills), settings, logins, schedules, chat history or installed tools, and never
anything outside ~/.ken: a person's own files are only ever copied in. (Removed chats/ in the inbox stays: the files
of an agent they removed.) Links are removed as links; what they point to is never touched.
"""
import logging
import os
import time
from pathlib import Path

log = logging.getLogger("ken.workspace")

DAY = 86400
KEEP_DAYS, UPLOAD_DAYS = 7, 1
EVERY = 6 * 3600  # how often the sweep runs
KEPT = "Removed chats"  # in the inbox: the files of an agent they removed (engine.REMOVED_CHATS), never swept


def in_the_cloud() -> bool:
    """A Ken on a computer in the cloud (KEN_PLATFORM names the host), not on a person's own."""
    return bool(os.environ.get("KEN_PLATFORM"))


SCRATCH = "tmp"  # Ken's scratch folder, in its own folder: cleared everywhere


def roots(home: Path, cloud: bool | None = None) -> list[Path]:
    """The folders the sweep looks in: all of Ken's workspace in the cloud; on a person's own computer only its
    scratch folder and the inbox (for the pieces of unfinished uploads)."""
    cloud = in_the_cloud() if cloud is None else cloud
    found = [home / SCRATCH, home / "inbox"]
    agents = home / "agents"
    if cloud:
        found += [home / "work", home / "outbox"]
        if agents.is_dir() and not agents.is_symlink():
            found += [a / "files" for a in agents.iterdir() if a.is_dir() and not a.is_symlink()]
    return [r for r in found if r.is_dir() and not r.is_symlink()]


def keep_days(path: Path, root: Path) -> int:
    return UPLOAD_DAYS if ".uploads" in path.relative_to(root).parts else KEEP_DAYS


def sweep(home: Path, now: float | None = None, cloud: bool | None = None) -> dict:
    """Delete what's past its time in Ken's workspace folders. Returns what it did, for the log."""
    now = time.time() if now is None else now
    cloud = in_the_cloud() if cloud is None else cloud
    home = home.resolve()
    removed, freed = 0, 0
    for root in roots(home, cloud):
        root = root.resolve()
        if home not in root.parents:  # only ever inside Ken's own folder
            continue
        whole = cloud or root == home / SCRATCH  # everything in it has its time; otherwise only upload pieces
        for dirpath, dirnames, filenames in os.walk(root, topdown=False, followlinks=False):
            here = Path(dirpath)
            if KEPT in here.relative_to(root).parts[:1]:
                continue  # a removed agent's files, kept for them on purpose
            for name in filenames + [d for d in dirnames if (here / d).is_symlink()]:
                path = here / name
                try:
                    if not whole and ".uploads" not in path.relative_to(root).parts:
                        continue  # on their own computer only the pieces of unfinished uploads ever go
                    st = path.lstat()
                    if now - st.st_mtime <= keep_days(path, root) * DAY:
                        continue
                    size = 0 if path.is_symlink() else st.st_size
                    path.unlink()  # a link goes as a link
                    removed, freed = removed + 1, freed + size
                except (OSError, ValueError):
                    continue
            if here != root and (whole or ".uploads" in here.relative_to(root).parts):
                try:
                    here.rmdir()  # only if it's now empty
                except OSError:
                    pass
    if removed:
        log.info("workspace sweep: removed %d files, freed %.1f MB", removed, freed / 1e6)
    return {"removed": removed, "freed_bytes": freed}


async def keep_tidy(home: Path) -> None:
    """Sweep now and every few hours, for as long as Ken runs."""
    import asyncio
    while True:
        try:
            await asyncio.to_thread(sweep, home)
        except Exception:
            log.exception("workspace sweep failed; trying again later")
        await asyncio.sleep(EVERY)
