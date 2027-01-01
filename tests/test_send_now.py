"""Stop and send. A message sent while Ken is busy waits for its next step. Send now (the app) makes Ken stop what it's
on and read it at once. Telegram stays quiet about a waiting message: no note under it and no button. When the AI
couldn't take the message into the reply under way, that reply is stopped and the message starts its own turn, which
hears the last one was cut short. People who do nothing get what they had before."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402
from engine import HOME  # noqa: E402
from test_engine import FakeSession, engine  # noqa: E402,F401

WEB = Path(__file__).resolve().parent.parent / "web"


class Long(FakeSession):
    """A reply that runs until it's stopped, on an AI that can't take a message mid-reply."""
    stopped = 0

    async def ask(self, prompt, on_text, on_tool=None, on_delta=None):
        self.brain.asks.append({"prompt": prompt, "system": self.system(), "cwd": self.cwd})
        if "build the site" not in prompt:
            await on_text("blue it is")
            return "blue it is"
        self.busy, self.cut = True, asyncio.Event()
        try:
            await on_text("Started on the site.")
            await self.cut.wait()
        finally:
            self.busy = False

    async def interrupt(self):
        self.stopped += 1
        self.cut.set()


async def not_aside(*a, **k):  # the message is about the work in progress: no answer on the side
    return False


async def until(check):
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never happened")


async def test_send_now_stops_the_reply_and_the_message_gets_its_own_turn(engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine.brain, "session", lambda **kw: Long(engine.brain, kw["cwd"], kw["system"], kw.get("resume")))
    engine._reply_aside = not_aside
    first = asyncio.ensure_future(engine.send_message(HOME, "build the site"))
    await until(lambda: HOME in engine.chats and engine.chats[HOME].busy)
    heard = []
    second = asyncio.ensure_future(engine.send_message(HOME, "make it blue", steer=True, waiting=heard.append))
    await until(lambda: engine.chat_view(HOME)["queued"])
    assert heard == [True] and len(engine.brain.asks) == 1 and not second.done()  # it waits; nothing was stopped

    assert await engine.send_now(HOME)
    await asyncio.wait_for(asyncio.gather(first, second), 2)
    assert engine.chats[HOME].stopped == 1 and heard == [True, False] and not engine.chat_view(HOME)["queued"]
    turn = engine.brain.asks[1]["prompt"]
    assert "make it blue" in turn and "your previous reply was stopped part-way" in turn  # never cut short silently
    said = [m["text"] for m in engine.messages(HOME)]
    assert said == ["build the site", "Started on the site.", "make it blue", "blue it is"]  # what Ken had done stays
    assert not await engine.send_now(HOME)  # nothing waits any more

    await engine.send_message(HOME, "thanks")  # the note is for that one turn only
    assert "stopped part-way" not in engine.brain.asks[2]["prompt"]


async def test_send_now_after_browser_switch_does_not_continue_old_work(engine, monkeypatch):  # noqa: F811
    engine._reply_aside = not_aside
    with monkeypatch.context() as patch:
        patch.setattr(engine.brain, "session", lambda **kw: Long(engine.brain, kw["cwd"], kw["system"], kw.get("resume")))
        first = asyncio.create_task(engine.send_message(HOME, "build the site"))
        await until(lambda: HOME in engine.chats and engine.chats[HOME].busy)
    engine.browser_changed()
    second = asyncio.create_task(engine.send_message(HOME, "read the new page", steer=True))
    await until(lambda: engine.queued.get(HOME))
    assert await engine.send_now(HOME)
    await asyncio.wait_for(asyncio.gather(first, second), 2)
    prompt = engine.brain.asks[1]["prompt"]
    assert "read the new page" in prompt and "Do not resume the earlier work" in prompt
    assert "carry on with it" not in prompt
    assert HOME not in engine._cut_short


async def test_doing_nothing_leaves_the_reply_alone(engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine.brain, "session", lambda **kw: Long(engine.brain, kw["cwd"], kw["system"], kw.get("resume")))
    engine._reply_aside = not_aside
    first = asyncio.ensure_future(engine.send_message(HOME, "build the site"))
    await until(lambda: HOME in engine.chats and engine.chats[HOME].busy)
    session = engine.chats[HOME]
    second = asyncio.ensure_future(engine.send_message(HOME, "make it blue", steer=True))
    await until(lambda: engine.chat_view(HOME)["queued"])
    session.cut.set()  # the reply ends by itself
    await asyncio.wait_for(asyncio.gather(first, second), 2)
    assert session.stopped == 0 and "stopped part-way" not in engine.brain.asks[1]["prompt"]


async def test_a_message_waiting_inside_the_reply_is_read_there(engine):  # noqa: F811
    # The AI took it into the reply under way (Claude): Send now makes it read it now, and the reply isn't ended.
    class Working(FakeSession):
        hurried = stopped = 0

        async def steer(self, prompt, taken=None):
            self.taken = taken
            return True

        async def read_now(self):
            self.hurried += 1
            return True

        async def interrupt(self):
            self.stopped += 1

    work = Working(engine.brain, str(engine.home_cwd), lambda: "", None)
    work.busy = True
    engine.chats[HOME] = work
    engine._reply_aside = not_aside
    lock = engine.chat_locks.setdefault(HOME, asyncio.Lock())
    await lock.acquire()
    heard = []
    try:
        assert await engine.send_message(HOME, "make it blue", steer=True, waiting=heard.append)
        assert heard == [True]
        assert await engine.send_now(HOME) and (work.hurried, work.stopped) == (1, 0)
        work.taken()
        assert heard == [True, False] and HOME not in engine._cut_short
    finally:
        lock.release()


async def test_telegram_says_nothing_about_a_message_that_waits(monkeypatch):
    """Sent while Ken is busy: it still reaches the engine, in order, to be read at Ken's next step. All they see is
    the 👀 on their own message: no note is sent and no button is shown (owner, 2026-12-27)."""
    calls, sent, reactions = [], [], []

    async def send_message(pid, text, files=None, **kw):
        calls.append((text, kw))

    async def nothing(*a, **k):
        pass

    async def reply_text(text, **kw):
        sent.append((text, kw))

    async def set_reaction(emoji, **kw):
        reactions.append(emoji)

    monkeypatch.setattr(bot, "ENGINE", SimpleNamespace(send_message=send_message, chat_busy=lambda pid: True, is_off=lambda: False))
    monkeypatch.setattr(bot, "asking_ai", lambda: False)
    for name in ("keep_typing", "flush_outbox", "sync_identity"):
        monkeypatch.setattr(bot, name, nothing)
    monkeypatch.setattr(bot, "apply_model_request", lambda: None)
    monkeypatch.setattr(bot, "BORN_FLAG", SimpleNamespace(touch=lambda **k: None))

    def update(message_id):
        message = SimpleNamespace(message_id=message_id, reply_text=reply_text, set_reaction=set_reaction)
        return SimpleNamespace(effective_chat=SimpleNamespace(id=1), effective_message=message, get_bot=lambda: None)

    await bot.handle_prompt(update(7), "first")
    await bot.handle_prompt(update(8), "second")
    assert [(text, kw["origin"], kw["steer"]) for text, kw in calls] == [("first", 7, True), ("second", 8, True)]
    assert all(kw.get("waiting") is None for _, kw in calls)  # nothing to show while it waits
    assert sent == [] and len(reactions) == 2


def test_telegram_has_no_waiting_note_or_button_and_the_app_says_what_send_now_does():
    source = (WEB.parent / "bot.py").read_text()
    assert "next step." not in source and "answer this now" not in source and '"^now:"' not in source
    line = next(l for l in (WEB / "app.js").read_text().splitlines() if "queued.includes(m.id)" in l)
    assert "Send now" in line and "Stop what Ken is doing" in line
