"""Their Library keeps the originals (hosted Ken). Every photo and video they send in a chat, and every video Ken sends
them, goes into their Library in the background. So nothing is lost when this computer's small disk is tidied
(workspace.py), and Ken can always fetch it back (`ken --library find` / `get`). This computer only holds working copies.

A ledger (~/.ken/library-kept.db) maps each file (inode, size, modified time) to its Library item, so nothing goes up
twice: not a file sent again, nor one Ken also links or adds itself. A full Library (the site's 413) pauses saving for a
while and leaves the files here; Ken is told so in its notes. Nothing here ever deletes a file.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path

PHOTOS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif"}
VIDEOS = {".mp4", ".mov", ".m4v", ".mkv"}  # not .webm: the web app's voice notes are .webm audio
SETTLED_S = 30  # an upload still being written isn't saved yet
FULL_PAUSE_S = 6 * 3600  # after the Library said it's full, try again this much later
SKIP = {".uploads", "Removed chats", "library", "previews"}  # pieces in flight, a removed agent's files (engine
# sends those itself), copies fetched from the Library (work/library), watching copies

_lock = threading.Lock()


class Full(Exception):
    """Their Library has no room for this file."""


def _db(home: Path) -> sqlite3.Connection:
    c = sqlite3.connect(home / "library-kept.db", timeout=30)
    c.execute("CREATE TABLE IF NOT EXISTS kept (ino INTEGER, size INTEGER, mtime REAL, item TEXT, path TEXT, at REAL, "
              "PRIMARY KEY (ino, size, mtime))")
    c.execute("CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT)")
    return c


def _ident(path: Path) -> tuple[int, int, float]:
    st = path.stat()
    return st.st_ino, st.st_size, round(st.st_mtime, 3)


def is_media(path: Path, video_only: bool = False) -> bool:
    s = path.suffix.lower()
    return s in VIDEOS if video_only else s in PHOTOS | VIDEOS


def full_until(home: Path) -> float:
    try:
        with _db(home) as c:
            row = c.execute("SELECT v FROM state WHERE k='full_until'").fetchone()
        return float(row[0]) if row else 0
    except (sqlite3.Error, ValueError):
        return 0


def is_full(home: Path) -> bool:
    return full_until(home) > time.time()


def kept_ids(home: Path) -> set[str]:
    """The Library items saved here automatically (not ones they put in themselves)."""
    try:
        with _db(home) as c:
            return {r[0] for r in c.execute("SELECT item FROM kept")}
    except sqlite3.Error:
        return set()


def keep(home: Path, path: Path) -> str | None:
    """`path` into their Library once; its item id (the one it already has, if it went before). None: it isn't a file.
    Raises Full (and pauses saving) when there's no room, library.Off when there's no Library."""
    import library
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        return None
    with _lock:
        ident = _ident(path)
        with _db(home) as c:
            row = c.execute("SELECT item FROM kept WHERE ino=? AND size=? AND mtime=?", ident).fetchone()
        if row:
            return row[0]
        try:
            item = library.add(path)
        except library.Refused as e:
            if e.status == 413:
                with _db(home) as c:
                    c.execute("INSERT OR REPLACE INTO state VALUES ('full_until', ?)", (str(time.time() + FULL_PAUSE_S),))
                raise Full(str(e)) from None
            raise
        with _db(home) as c:
            c.execute("INSERT OR REPLACE INTO kept VALUES (?, ?, ?, ?, ?, ?)", (*ident, item, str(path), time.time()))
            c.execute("DELETE FROM state WHERE k='full_until'")
        return item


def uploads(home: Path) -> list[Path]:
    """Photos and videos they sent in a chat (Ken's chat and each agent's), finished arriving, oldest first."""
    roots = [home / "inbox"]
    agents = home / "agents"
    if agents.is_dir():
        roots += [a / "files" for a in agents.iterdir() if a.is_dir() and not a.is_symlink()]
    found, now = [], time.time()
    for root in roots:
        if not root.is_dir() or root.is_symlink():
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in SKIP and not d.startswith(".")]
            for name in filenames:
                p = Path(dirpath) / name
                try:
                    if (name.startswith(".") or not is_media(p) or p.is_symlink()
                            or now - p.stat().st_mtime < SETTLED_S or p.stat().st_size == 0):
                        continue
                except OSError:
                    continue
                found.append(p)
    return sorted(found, key=lambda p: p.stat().st_mtime)


def save_uploads(home: Path, log=None, limit: int = 20) -> int | None:
    """Save what they sent that isn't in their Library yet. How many went up; None when there's no Library."""
    import library
    if is_full(home):
        return 0
    done = 0
    for p in uploads(home):
        if done >= limit:
            break
        try:
            with _db(home) as c:
                if c.execute("SELECT 1 FROM kept WHERE ino=? AND size=? AND mtime=?", _ident(p)).fetchone():
                    continue
            keep(home, p)
            done += 1
        except library.Off:
            return None
        except Full:
            if log:
                log.info("library: full, %s stays on this computer", p.name)
            break
        except Exception as e:  # one file mustn't stop the rest; it's tried again next pass
            if log:
                log.warning("library: couldn't save %s: %s", p.name, e)
    return done


def save_made(home: Path, path: Path, log=None) -> None:
    """A video Ken just sent them (named in a reply): into their Library, so every version they saw is kept."""
    import library
    path = Path(path)
    try:
        rel = path.resolve().relative_to(home.resolve())
        if any(part in SKIP for part in rel.parts):
            return
    except (OSError, ValueError):
        pass  # outside Ken's folder: still theirs to keep
    if not is_media(path, video_only=True) or is_full(home):
        return
    try:
        keep(home, path)
    except (library.Off, Full):
        pass
    except Exception as e:
        if log:
            log.warning("library: couldn't save %s: %s", path.name, e)
