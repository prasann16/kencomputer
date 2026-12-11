"""Their Library keeps the originals (keeper.py): what they send in a chat and the videos Ken sends them go up once,
in the background; a full Library pauses saving and leaves the files here; nothing is ever deleted."""
import os
import time
from pathlib import Path

import keeper
import library


def _old(p: Path, data: bytes | None = None) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if data is not None else p.name.encode() * 10)
    t = time.time() - 120
    os.utime(p, (t, t))
    return p


def _fake_add(monkeypatch, refuse: int | None = None):
    added = []

    def add(path):
        if refuse:
            raise library.Refused("That's more than your plan's 2 GB of storage.", refuse)
        added.append(Path(path).name)
        return f"{len(added):016x}"

    monkeypatch.setattr(library, "add", add)
    return added


def test_their_chat_photos_and_videos_go_up_once(tmp_path, monkeypatch):
    added = _fake_add(monkeypatch)
    _old(tmp_path / "inbox" / "IMG_1.MOV")
    _old(tmp_path / "inbox" / "beach.jpg")
    _old(tmp_path / "agents" / "brand" / "files" / "clip.mp4")
    _old(tmp_path / "inbox" / "notes.pdf")  # not a photo or video
    _old(tmp_path / "inbox" / "voice.webm")  # a voice note
    _old(tmp_path / "inbox" / ".uploads" / "x.mp4")  # pieces still arriving
    _old(tmp_path / "inbox" / "Removed chats" / "old" / "a.mp4")  # a removed agent's files: the engine sends those
    _old(tmp_path / "agents" / "brand" / "files" / "drafts" / "frame.png")  # a bot's own work below its files
    (tmp_path / "inbox" / "fresh.mp4").write_bytes(b"still being written")
    assert keeper.save_uploads(tmp_path) == 3
    assert sorted(added) == ["IMG_1.MOV", "beach.jpg", "clip.mp4"]
    assert keeper.save_uploads(tmp_path) == 0  # nothing twice
    _old(tmp_path / "inbox" / "IMG_1 (1).MOV", b"IMG_1.MOV" * 10)  # the same clip sent again
    assert keeper.save_uploads(tmp_path) == 0
    assert len(keeper.kept_ids(tmp_path)) == 3
    assert (tmp_path / "inbox" / "IMG_1.MOV").exists()  # never deletes


def test_a_file_ken_links_or_adds_itself_isnt_saved_again(tmp_path, monkeypatch, capsys):
    added = _fake_add(monkeypatch)
    clip = _old(tmp_path / "inbox" / "IMG_2.MOV")
    keeper.save_uploads(tmp_path)
    monkeypatch.setattr(library, "call", lambda *a, **k: {"url": "https://x/l", "hours": 24})
    assert library.main(["link", str(clip)], tmp_path) == 0
    assert library.main(["add", str(clip)], tmp_path) == 0
    assert added == ["IMG_2.MOV"]


def test_a_full_library_pauses_and_leaves_files_here(tmp_path, monkeypatch):
    _fake_add(monkeypatch, refuse=413)
    _old(tmp_path / "inbox" / "big.mov")
    assert keeper.save_uploads(tmp_path) == 0
    assert keeper.is_full(tmp_path)
    added = _fake_add(monkeypatch)
    assert keeper.save_uploads(tmp_path) == 0 and added == []  # paused, not hammering the site
    monkeypatch.setattr(keeper, "FULL_PAUSE_S", 0)
    keeper._db(tmp_path).execute("DELETE FROM state").connection.commit()
    assert keeper.save_uploads(tmp_path) == 1 and not keeper.is_full(tmp_path)


def test_no_library_means_nothing_happens(tmp_path, monkeypatch):
    def off(path):
        raise library.Off()

    monkeypatch.setattr(library, "add", off)
    _old(tmp_path / "inbox" / "a.jpg")
    assert keeper.save_uploads(tmp_path) is None


def test_videos_ken_sends_are_kept_but_not_library_copies_or_photos(tmp_path, monkeypatch):
    added = _fake_add(monkeypatch)
    reel = _old(tmp_path / "work" / "reels" / "lisbon-v2.mp4")
    keeper.save_made(tmp_path, reel)
    keeper.save_made(tmp_path, reel)
    keeper.save_made(tmp_path, _old(tmp_path / "work" / "library" / "IMG_9.MOV"))  # fetched from the Library
    keeper.save_made(tmp_path, _old(tmp_path / "work" / "thumb.jpg"))
    assert added == ["lisbon-v2.mp4"]
    _old(reel, b"a re-edit at the same path")
    keeper.save_made(tmp_path, reel)
    assert added == ["lisbon-v2.mp4", "lisbon-v2.mp4"]  # each version they saw
