import os
import time

from workspace import DAY, sweep


def make(path, days_old, data=b"x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    t = time.time() - days_old * DAY
    os.utime(path, (t, t))
    return path


def test_sweep_keeps_the_brain_and_clears_old_work(tmp_path):
    home = tmp_path / ".ken"
    brain = [make(home / "memory" / "notes.md", 400), make(home / "SOUL.md", 400), make(home / "skills" / "x" / "SKILL.md", 400),
             make(home / ".env", 400), make(home / "jobs.json", 400), make(home / "app.db", 400),
             make(home / "tools" / "remotion-kit" / "big.bin", 400)]
    outside = make(tmp_path / "Movies" / "my-video.mov", 400)  # a person's own file: never touched

    raw_old = make(home / "inbox" / "IMG_1.MOV", 8)
    raw_new = make(home / "inbox" / "IMG_2.MOV", 1)
    cut_old = make(home / "work" / "videos" / "porto" / "cut.mp4", 8)
    reel_kept = make(home / "work" / "videos" / "river" / "reel.mp4", 5)
    cut_kept = make(home / "work" / "videos" / "river" / "cut.mp4", 6)
    reel_old = make(home / "work" / "videos" / "porto" / "reel.mp4", 8)
    sent_kept = make(home / "outbox" / "clip.mp4", 6)
    piece_old = make(home / "inbox" / ".uploads" / "abc.part", 2)
    doc_kept = make(home / "inbox" / "lease.pdf", 6)
    doc_old = make(home / "inbox" / "old.pdf", 8)
    agent_old = make(home / "agents" / "helper" / "files" / "voice.webm", 8)
    target = make(tmp_path / "kit" / "node_modules" / "pkg.js", 0)
    link = home / "work" / "videos" / "porto" / "node_modules"
    link.symlink_to(target.parent)
    old = time.time() - 9 * DAY
    if os.utime in os.supports_follow_symlinks:  # not on Windows; the sweep then goes by the folder's own time
        os.utime(link, (old, old), follow_symlinks=False)

    did = sweep(home, cloud=True)  # a Ken in the cloud: where it works is cleared too

    for p in brain + [outside, raw_new, reel_kept, cut_kept, sent_kept, doc_kept, target]:
        assert p.exists(), p
    for p in (raw_old, cut_old, reel_old, piece_old, doc_old, agent_old):
        assert not p.exists(), p
    assert (home / "inbox").is_dir()  # the workspace folders themselves stay
    if os.utime in os.supports_follow_symlinks:  # where the link could be made old (not Windows)
        assert not link.is_symlink() and target.exists()  # the link went, what it pointed to stayed
        assert not (home / "work" / "videos" / "porto").exists()  # emptied folders go too
        assert did["removed"] == 7  # six files and one link
    else:
        assert did["removed"] == 6  # the six old files; the fresh-looking link stays


def test_sweep_never_leaves_kens_folder_through_a_linked_workspace(tmp_path):
    home = tmp_path / ".ken"
    home.mkdir()
    elsewhere = make(tmp_path / "Documents" / "talk.mov", 400)
    (home / "work").symlink_to(elsewhere.parent)  # a workspace folder that is itself a link is skipped
    sweep(home)
    assert elsewhere.exists()


def test_on_their_own_computer_nothing_is_deleted_on_a_timer(tmp_path, monkeypatch):
    """Their projects, Ken's notes and its code live in work, and what they sent Ken and got back are theirs too:
    untouched for a week, a year, all of it stays. (The first Mac app with the sweep deleted 15,000 files from a work
    folder in one night.) Only the pieces of an upload that never finished go."""
    monkeypatch.delenv("KEN_PLATFORM", raising=False)
    home = tmp_path / ".ken"
    theirs = [make(home / "work" / "SOUL.md", 400), make(home / "work" / "todo.md", 30),
              make(home / "work" / "taxes-2026" / "README.md", 9), make(home / "work" / "site" / "src" / "index.html", 60),
              make(home / "work" / "videos" / "porto" / "raw.mov", 90), make(home / "agents" / "helper" / "files" / "notes.md", 30),
              make(home / "inbox" / "lease.pdf", 400), make(home / "outbox" / "clip.mp4", 400)]
    empty = home / "work" / "new-project"
    empty.mkdir()
    link = home / "work" / "site" / "node_modules"
    target = make(tmp_path / "kit" / "pkg.js", 0)
    link.symlink_to(target.parent)
    piece_old, piece_new = make(home / "inbox" / ".uploads" / "abc" / "1.part", 2), make(home / "inbox" / ".uploads" / "def" / "1.part", 0)
    scratch_old, scratch_new = make(home / "tmp" / "try" / "frame-001.png", 8), make(home / "tmp" / "probe.json", 6)

    did = sweep(home)

    for p in theirs + [target, piece_new, scratch_new]:
        assert p.exists(), p
    assert link.is_symlink() and empty.is_dir()  # not even an empty folder of theirs is tidied away
    assert not piece_old.exists() and not piece_old.parent.exists()
    assert not scratch_old.exists() and not scratch_old.parent.exists() and (home / "tmp").is_dir()  # Ken's scratch goes
    assert did["removed"] == 2
    monkeypatch.setenv("KEN_PLATFORM", "ken-hosted")  # the same folders on a Ken in the cloud are still cleared
    assert sweep(home)["removed"] >= len(theirs)
