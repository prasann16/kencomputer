"""Reels: every version is the MP4. The browser preview went black for the owner and couldn't be made to always
play (2026-12-02), so it's gone; links sent before then say they've expired."""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("KEN_HOME", tempfile.mkdtemp())  # never a live Ken (see conftest.py)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import video_kit  # noqa: E402
from test_hosted import engine, signed_in  # noqa: E402,F401


async def test_an_old_preview_link_says_it_has_expired(engine, aiohttp_client):  # noqa: F811
    # The site shows "This preview has expired" for a JSON 404 (ken-hosted watch.ts); the old in-app page is gone.
    app, client = await signed_in(engine, aiohttp_client)
    r = await client.get("/api/reel-shared/" + "a" * 24 + "/")
    assert r.status == 404 and r.headers["Content-Type"].startswith("application/json")
    assert (await client.get("/reel/left-sf/")).status == 404



def drew(folder, args, calls, code=0):
    """A stand-in for the kit's scripts: notes which ran, and a render that worked leaves its file."""
    calls.append(args[0])
    if not code:
        (folder / "reel.mp4").write_bytes(args[0].encode())
    return code

def test_no_preview_left_in_the_kit():
    assert not any("preview" in name for name in video_kit.ENGINE)
    assert "--video-preview" not in video_kit.__doc__


def test_ken_runs_every_video_command_video_kit_has():
    # A command video_kit has but bot.py doesn't send on is refused ("This Ken doesn't have --video-...").
    import re
    bot = (Path(__file__).resolve().parent.parent / "bot.py").read_text()
    sent = set(re.findall(r'\["(--video-[a-z]+)"\]', bot[:4000]))
    doc = set(re.findall(r"ken (--video-[a-z]+)", video_kit.__doc__))
    assert doc and doc <= sent, doc - sent


def test_every_render_makes_the_file_and_final_changes_nothing(tmp_path, monkeypatch):
    folder = tmp_path / "work" / "videos" / "day1"
    folder.mkdir(parents=True)
    (folder / "props.json").write_text(json.dumps({"durationSeconds": 5}))
    calls = []
    monkeypatch.setattr(video_kit, "_project", lambda *a, **k: None)
    monkeypatch.setattr(video_kit, "_room_for_fast", lambda folder: True)
    monkeypatch.setattr(video_kit, "_node", lambda home, folder, args: drew(folder, args, calls))
    video_kit.render(tmp_path, folder, say=lambda *_: None)
    video_kit.render(tmp_path, folder, say=lambda *_: None, final=True)
    assert calls == ["compose.mjs", "compose.mjs"]
