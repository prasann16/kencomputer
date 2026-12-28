"""Stop and send. A message sent while Ken is busy waits for its next step. Send now (the app) and Stop and answer this
now (Telegram) make Ken stop what it's on and read it at once. When the AI couldn't take the message into the reply
under way, that reply is stopped and the message starts its own turn, which hears the last one was cut short. People
who do nothing get what they had before."""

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


def telegram_message():
    sent = []

    class Note:
        deleted = False

        async def delete(self):
            self.deleted = True

    async def reply_text(text, **kw):
        sent.append((text, kw, Note()))
        return sent[-1][2]

    return SimpleNamespace(message_id=7, reply_text=reply_text), sent


async def test_telegram_puts_a_button_under_a_waiting_message_and_takes_it_away_once_read():
    message, sent = telegram_message()
    waiting = bot.waiting_note(SimpleNamespace(effective_message=message))
    waiting(False)  # read at once: nothing to show
    await asyncio.sleep(0)
    assert sent == []
    waiting(True)
    await until(lambda: sent)
    text, kw, note = sent[0]
    button = kw["reply_markup"].inline_keyboard[0][0]
    assert "next step" in text and kw["do_quote"] and kw["disable_notification"]
    assert (button.text, button.callback_data) == (bot.NOW_BUTTON, "now:go") and "Stop and answer this now" in button.text
    waiting(False)  # Ken has read it
    await until(lambda: note.deleted)
    assert len(sent) == 1


async def test_the_telegram_button_makes_ken_read_it_now(monkeypatch):
    asked, answers, edits = [], [], []
    waits = [True, False]

    async def send_now(pid):
        asked.append(pid)
        return waits.pop(0)

    monkeypatch.setattr(bot, "ALLOWED_USER_ID", 111)
    monkeypatch.setattr(bot, "ENGINE", SimpleNamespace(send_now=send_now))

    def tap(uid):
        async def answer(text):
            answers.append(text)

        async def edit_message_text(text, **kw):
            edits.append(text)

        async def delete():
            edits.append("deleted")

        return SimpleNamespace(callback_query=SimpleNamespace(
            from_user=SimpleNamespace(id=uid), data="now:go", answer=answer, edit_message_text=edit_message_text,
            message=SimpleNamespace(delete=delete)))

    await bot.on_now_pick(tap(222), None)  # a stranger: nothing
    assert asked == []
    await bot.on_now_pick(tap(111), None)
    assert asked == [HOME] and answers == ["Stopping to read it now."] and edits == ["⏭ Reading it now."]
    await bot.on_now_pick(tap(111), None)  # tapped again after Ken read it
    assert answers[-1] == "Ken has already read it." and edits[-1] == "deleted"


async def test_a_telegram_message_tells_the_engine_how_to_show_it_waiting(monkeypatch):
    calls = []

    async def send_message(pid, text, files=None, **kw):
        calls.append(kw.get("waiting"))

    async def nothing(*a, **k):
        pass

    monkeypatch.setattr(bot, "ENGINE", SimpleNamespace(send_message=send_message, chat_busy=lambda pid: False, is_off=lambda: False))
    monkeypatch.setattr(bot, "asking_ai", lambda: False)
    for name in ("keep_typing", "flush_outbox", "sync_identity"):
        monkeypatch.setattr(bot, name, nothing)
    monkeypatch.setattr(bot, "apply_model_request", lambda: None)
    monkeypatch.setattr(bot, "BORN_FLAG", SimpleNamespace(touch=lambda **k: None))
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=1), effective_message=SimpleNamespace(message_id=7), get_bot=lambda: None)
    await bot.handle_prompt(update, "make it blue")
    await bot.handle_prompt(update, "(They pressed Start…)")  # Ken's own nudge isn't theirs to hurry
    assert callable(calls[0]) and calls[1] is None


def test_the_bot_listens_for_the_button_and_the_app_says_what_send_now_does():
    assert 'CallbackQueryHandler(on_now_pick, pattern=r"^now:")' in (WEB.parent / "bot.py").read_text()
    line = next(l for l in (WEB / "app.js").read_text().splitlines() if "queued.includes(m.id)" in l)
    assert "Send now" in line and "Stop what Ken is doing" in line
