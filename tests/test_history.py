"""Looking back: a Clear can be undone (nothing in a chat is ever deleted). One engine answers the web app and the phone."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

os.environ["KEN_HOME"] = tempfile.mkdtemp()  # never a live Ken (see conftest.py)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine import HOME  # noqa: E402
from test_hosted import engine, signed_in  # noqa: E402,F401


async def test_undo_clear_brings_the_thread_back(engine, aiohttp_client):  # noqa: F811
    app, client = await signed_in(engine, aiohttp_client)
    engine.log_message(HOME, "you", "plan my trip to Porto")
    engine.log_message(HOME, "ken", "Here's a plan.")
    assert (await client.post(f"/api/chats/{HOME}/reset", json={})).status == 200
    await asyncio.gather(*engine._bg)
    assert (await (await client.get(f"/api/chats/{HOME}")).json())["messages"] == []

    r = await client.post(f"/api/chats/{HOME}/unclear", json={})
    assert r.status == 200
    view = await r.json()
    assert [m["text"] for m in view["messages"]] == ["plan my trip to Porto", "Here's a plan."]
    assert view["cleared_at"] == 0  # as it was: never cleared
    assert engine.kv_get(f"primer:{HOME}") == "1"  # the AI's next turn hears the restored thread
    assert (await client.post(f"/api/chats/{HOME}/unclear", json={})).status == 409  # only the latest Clear


async def test_undo_goes_back_to_the_clear_before(engine, aiohttp_client):  # noqa: F811
    app, client = await signed_in(engine, aiohttp_client)
    engine.log_message(HOME, "ken", "first")
    await engine.reset_chat(HOME, clear=True)
    first_clear = engine.chat_view(HOME)["cleared_at"]
    engine.log_message(HOME, "ken", "second")
    await engine.reset_chat(HOME, clear=True)
    await asyncio.gather(*engine._bg)
    view = await (await client.post(f"/api/chats/{HOME}/unclear", json={})).json()
    assert [m["text"] for m in view["messages"]] == ["second"] and view["cleared_at"] == first_clear


async def test_hearing_a_voice_note_leaves_no_files_in_kens_chat(engine, aiohttp_client):  # noqa: F811
    """Only the words come back: the apps save the recording in the chat it's for. A copy, and the transcript files a
    transcription leaves next to it, used to show up in Ken's own chat whichever chat the note was for (2026-12-02)."""
    def transcribe(path):
        open(path.rsplit(".", 1)[0] + ".srt", "w").write("1\n")  # what a captioning transcriber leaves behind
        return "This is my voiceover."
    app, client = await signed_in(engine, aiohttp_client, transcribe=transcribe)
    before = set(engine.files_dir(HOME).glob("*")) if engine.files_dir(HOME).exists() else set()
    r = await client.post("/api/voice", data=b"fake-audio", headers={"content-type": "audio/webm"})
    assert r.status == 200 and await r.json() == {"text": "This is my voiceover."}
    after = set(engine.files_dir(HOME).glob("*")) if engine.files_dir(HOME).exists() else set()
    assert after == before and not list(engine.home.glob("voice-*"))


def test_a_telegram_voice_note_keeps_its_recording(tmp_path, monkeypatch):
    import bot
    monkeypatch.setattr(bot, "INBOX_DIR", tmp_path)
    first = bot.keep_voice_note(None, ".oga")
    first.write_bytes(b"x")
    second = bot.keep_voice_note(first.name, ".oga")
    assert first.parent == tmp_path and first.suffix == ".oga" and second != first
    assert str(first) in bot.voice_prompt("My voiceover.", first) and bot.voice_prompt("My voiceover.", first).startswith("My voiceover.")


async def test_a_voice_note_with_a_photo_goes_as_one_message(engine, aiohttp_client):  # noqa: F811
    """Recording a voice note with a photo attached: one message, and Ken hears the note about that photo."""
    app, client = await signed_in(engine, aiohttp_client)
    r = await client.post(f"/api/chats/{HOME}/messages", json={
        "text": "Is this the right size?", "files": ["voice-17943.m4a", "IMG_1.jpg"], "client_id": "v1",
        "voice": {"seconds": 3, "peaks": [0.2, 0.5]}})
    assert r.status == 200
    message = (await r.json())["message"]
    assert message["files"] == ["voice-17943.m4a", "IMG_1.jpg"] and message["voice"]["seconds"] == 3
    await asyncio.gather(*engine._bg)
    prompt = engine.brain.asks[-1]["prompt"]
    attached = prompt.split("(Attached in", 1)[1].split(")", 1)[0]
    assert "IMG_1.jpg" in attached and "voice-17943.m4a" not in attached and "voice note" in prompt
