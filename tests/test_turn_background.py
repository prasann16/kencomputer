"""A chat reply still going after TURN_BACKGROUND_AFTER carries on as a background job of that chat: its pill shows,
the chat is free (a new message is answered on the side), what it says still lands in the chat, and stopping the pill
stops it. Many short steps kept the chat busy for minutes (owner, 2026-12-02)."""
import asyncio

import pytest

import engine as engine_mod
from engine import HOME
from test_engine import FakeSession, engine  # noqa: F401


class Long(FakeSession):
    """A reply that searches the web for a while: short steps that add up."""
    gate: asyncio.Event

    async def ask(self, prompt, on_text, on_tool=None, on_delta=None):
        self.brain.asks.append({"prompt": prompt, "system": self.system(), "cwd": self.cwd})
        if "busy in the main chat" in self.system():  # the side reply to a new message
            await on_text("4")
            return "4"
        if "name pieces of work" in self.system():  # its pill's name
            await on_text("Finding contract leads.")
            return "Finding contract leads."
        self.busy = True
        try:
            await on_text("Looking now.")
            while not Long.gate.is_set():
                if on_tool:
                    await on_tool("Search · weworkremotely contract AI")
                if on_delta:
                    await on_delta("…")
                await asyncio.sleep(0.02)
            if getattr(self, "interrupted", False):
                return ""  # an interrupted reply just ends
            await on_text("Here are the top 3 leads.")
            return "Here are the top 3 leads."
        finally:
            self.busy = False

    async def interrupt(self):
        self.interrupted = True
        Long.gate.set()


@pytest.fixture
def long_replies(engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine_mod, "TURN_BACKGROUND_AFTER", 0.1)
    Long.gate = asyncio.Event()
    engine.brain.session = lambda **kw: Long(engine.brain, kw["cwd"], kw["system"], kw.get("resume"), kw.get("model_fn"),
                                             kw.get("mcp_fn"), kw.get("env_fn"))
    events = []
    q = engine.subscribe()

    def drain():
        while not q.empty():
            events.append(q.get_nowait())
        return events
    return drain


async def test_a_long_reply_becomes_a_job_and_the_chat_is_free(engine, long_replies):  # noqa: F811
    turn = asyncio.create_task(engine.send_message(HOME, "find me contract leads", steer=True))
    await asyncio.sleep(0.05)
    assert engine.chat_working(HOME) and not engine.list_runs(active=True)  # a short reply: just the chat
    await asyncio.sleep(0.2)
    [run] = engine.list_runs(active=True)
    assert run["project"] == HOME and run["source"] == "chat" and run["title"] == "Finding contract leads"  # named, not their words
    assert not engine.chat_working(HOME) and engine.chat_view(HOME)["busy"] is False  # screens: the pill, a free chat
    ev = long_replies()
    assert any(e["type"] == "chat.busy" and e.get("busy") is False for e in ev)
    n_tools = sum(e["type"] == "chat.tool" for e in ev)
    await asyncio.sleep(0.1)
    ev = long_replies()
    assert sum(e["type"] == "chat.tool" for e in ev) == n_tools  # its steps go to the pill now, not the chat
    assert any(e["type"] == "run.tool" for e in ev)

    assert await engine.send_message(HOME, "what's 2+2?", steer=True)  # the chat answers at once, on the side
    assert engine.messages(HOME)[-1]["text"] == "4" and not turn.done()

    Long.gate.set()
    assert await turn
    texts = [m["text"] for m in engine.messages(HOME) if m["role"] == "ken"]
    assert texts[-1] == "Here are the top 3 leads."  # its result lands in the chat, as it said it
    row = engine.list_runs(active=False)[0]
    assert row["status"] == "done" and row["summary"] == "Here are the top 3 leads." and HOME not in engine.handed


async def test_stopping_the_pill_stops_the_reply(engine, long_replies):  # noqa: F811
    turn = asyncio.create_task(engine.send_message(HOME, "find me contract leads", steer=True))
    await asyncio.sleep(0.3)
    [run] = engine.list_runs(active=True)
    await engine.stop_run(run["id"], by="you")
    await turn
    assert engine._run_row(run["id"])["status"] == "stopped" and HOME not in engine.handed and not engine.chat_busy(HOME)


async def test_a_quick_reply_or_a_job_report_never_becomes_a_job(engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine_mod, "TURN_BACKGROUND_AFTER", 0.05)
    assert await engine.send_message(HOME, "hi")
    await asyncio.sleep(0.1)
    assert not engine.list_runs() and not engine.handed


async def test_a_restart_doesnt_announce_a_chat_reply_job_twice(engine):  # noqa: F811
    # The chat says itself that a reply was cut off and carries on (resume_interrupted); its pill just ends.
    engine.db.execute("INSERT INTO runs (id, project, title, prompt, source, status, created) VALUES "
                      "('r1', 'home', 'find leads', 'find leads', 'chat', 'running', 0)")
    engine.start()
    assert engine._run_row("r1")["status"] == "stopped"
    assert not any("restarted" in m["text"] for m in engine.messages(HOME))
    for t in engine._bg:
        t.cancel()
