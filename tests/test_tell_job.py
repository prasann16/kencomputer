"""Ken's chat can tell a background job something after it started: a correction, or what they said next.
Before, the only thing it could do to a running job was stop it."""
import asyncio
import json
import os
import time

import pytest

import engine as engine_mod
from brains import ClaudeSession, Session
from codex_brain import CodexSession
from engine import HOME, Engine
from test_engine import FakeBrain, FakeSession

REPORT = "(Your background job"


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path, FakeBrain())
    e.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    e.agents_dir.mkdir()
    e.requests_dir.mkdir()
    return e


class Working(FakeSession):
    """A job's AI in the middle of a long turn. `release` ends the turn. With `joins`, it takes a message into the
    turn under way (Claude Code and Codex both do); without, it takes nothing until the turn ends."""
    joins = True

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.release, self.working = asyncio.Event(), asyncio.Event()
        self.steered, self.read_nows, self.interrupted = [], 0, False

    async def ask(self, prompt, on_text, on_tool=None, on_delta=None):
        self.brain.asks.append({"prompt": prompt})
        if REPORT in prompt:
            return "told them"
        self.busy = True
        self.working.set()
        try:
            if len([a for a in self.brain.asks if REPORT not in a["prompt"]]) == 1:
                await self.release.wait()  # only the job's first turn is the long one
            await on_text(f"report {len(self.brain.asks)}")
            return f"report {len(self.brain.asks)}"
        finally:
            self.busy = False

    async def steer(self, prompt, taken=None):
        if not self.joins or not self.busy:
            return False
        self.steered.append(prompt)
        return True

    async def read_now(self):
        self.read_nows += 1
        return True

    async def interrupt(self):
        self.interrupted = True
        self.release.set()


def brain_of(engine, kind):
    made = []

    def session(*, cwd, system, resume=None, model_fn=None, mcp_fn=None, env_fn=None):
        made.append(kind(engine.brain, cwd, system, resume, model_fn, mcp_fn, env_fn))
        return made[-1]
    engine.brain.session = session
    return made


async def working(engine, made):
    for _ in range(100):
        await asyncio.sleep(0.01)
        if made and made[0].working.is_set():
            return made[0]
    raise AssertionError("the job never started")


async def all_done(engine):
    for _ in range(300):
        await asyncio.sleep(0.02)
        if all(t.done() for t in list(engine.run_tasks.values()) + list(engine._bg)):
            await asyncio.sleep(0.02)
            if all(t.done() for t in list(engine.run_tasks.values()) + list(engine._bg)):
                return
    raise AssertionError("still running")


def job_asks(engine):
    return [a["prompt"] for a in engine.brain.asks if REPORT not in a["prompt"] and "did not reach it" not in a["prompt"]]


def request(engine, name, **req):
    f = engine.requests_dir / name
    f.write_text(json.dumps(req))
    os.utime(f, (time.time() - 5,) * 2)
    engine._ingest(f)
    err = engine.requests_dir / "rejected" / (name + ".error.txt")
    return err.read_text() if err.exists() else None


def test_kens_chat_is_told_it_can_tell_a_job(engine):
    text = engine.system(HOME)
    assert '{"type": "tell", "run": "<id>", "text": "..."}' in text
    assert "Never stop and restart a job just to change or add something: tell it." in text


def test_both_ais_take_a_note_into_the_turn_under_way():
    # The engine relies on it for "read at its next step"; an AI without it still gets the note when its turn ends (below).
    assert ClaudeSession.steer is not Session.steer
    assert CodexSession.steer is not Session.steer


async def test_a_note_for_no_job_or_a_finished_one_is_refused_where_ken_can_read_why(engine):
    assert "there is no background job with the id 'nope'" in request(engine, "a.json", type="tell", run="nope", text="hi")
    run = engine.start_run(HOME, "Reel", "edit the video", source="ken")
    await all_done(engine)
    why = request(engine, "b.json", type="tell", run=run["id"], text="use the other file")
    assert 'the background job "Reel"' in why and "already ended (done)" in why and "Start a new job" in why
    assert request(engine, "c.json", type="tell", run=run["id"], text="  ") == "a note for a background job needs some text\n"
    assert engine._run_row(run["id"])["prompt"] == "edit the video" and not engine.run_notes
    assert job_asks(engine) == ["edit the video"]  # nothing reached the AI


async def test_a_job_still_waiting_gets_the_note_in_its_brief(engine):
    run = engine.start_run(HOME, "Reel", "edit the video", source="ken")
    assert run["status"] == "queued"
    assert request(engine, "a.json", type="tell", run=run["id"], text="use take 2, not take 1") is None
    engine.tell_run(run["id"], "and keep it under a minute")
    await all_done(engine)
    asked = job_asks(engine)
    assert len(asked) == 1 and asked[0].startswith("edit the video")  # one ask: the brief, with both notes, in order
    assert asked[0].index("use take 2, not take 1") < asked[0].index("and keep it under a minute")
    assert engine._run_row(run["id"])["status"] == "done" and not engine.run_notes


async def test_a_running_job_reads_the_note_at_once_and_carries_on(engine):
    made = brain_of(engine, Working)
    q = engine.subscribe()
    run = engine.start_run(HOME, "Reel", "edit the video", source="ken")
    session = await working(engine, made)
    assert request(engine, "a.json", type="tell", run=run["id"], text="wrong file: use take 2") is None
    assert engine._run_row(run["id"])["activity"] == "Ken added: wrong file: use take 2"  # on the job's pill
    await asyncio.sleep(0.05)
    engine.tell_run(run["id"], "and keep it under a minute")  # several in a row: each one lands
    await asyncio.sleep(0.05)
    assert len(session.steered) == 2 and session.read_nows == 0  # joined the turn; the step under way was not cut short
    assert "wrong file: use take 2" in session.steered[0] and "carry on from where you were" in session.steered[0]
    assert "and keep it under a minute" in session.steered[1] and "wrong file" not in session.steered[1]
    assert not session.interrupted and engine._run_row(run["id"])["status"] == "running"  # told, not stopped
    session.release.set()
    await all_done(engine)
    assert job_asks(engine) == ["edit the video"]  # the same turn: nothing was asked again
    assert engine._run_row(run["id"])["status"] == "done" and not engine.run_notes
    told = [e["text"] for e in (q.get_nowait() for _ in range(q.qsize())) if e["type"] == "run.tool"]
    assert told == ["Ken added: wrong file: use take 2", "Ken added: and keep it under a minute"]


async def test_an_ai_that_takes_nothing_mid_turn_reads_the_notes_when_its_turn_ends(engine):
    class Deaf(Working):
        joins = False
    made = brain_of(engine, Deaf)
    run = engine.start_run(HOME, "Reel", "edit the video", source="ken")
    session = await working(engine, made)
    engine.tell_run(run["id"], "wrong file: use take 2")
    engine.tell_run(run["id"], "and keep it under a minute")
    await asyncio.sleep(0.05)
    assert not session.steered and engine.run_notes[run["id"]] == ["wrong file: use take 2", "and keep it under a minute"]
    session.release.set()
    await all_done(engine)
    asked = job_asks(engine)
    assert len(asked) == 2 and asked[0] == "edit the video"  # a second turn in the same conversation, both notes in it
    assert "wrong file: use take 2" in asked[1] and "and keep it under a minute" in asked[1]
    row = engine._run_row(run["id"])
    assert row["status"] == "done" and row["summary"] == "report 2"  # the report is the one written after the notes
    assert len(made) == 2 and not engine.run_notes  # the job's session and the chat's, no third


async def test_stop_wins_over_a_note_still_waiting(engine):
    class Deaf(Working):
        joins = False
    made = brain_of(engine, Deaf)
    run = engine.start_run(HOME, "Reel", "edit the video", source="ken")
    await working(engine, made)
    engine.tell_run(run["id"], "use take 2")
    await engine.stop_run(run["id"], by="Ken")
    await all_done(engine)
    assert job_asks(engine) == ["edit the video"] and engine._run_row(run["id"])["status"] == "stopped"
    assert not engine.run_notes
    with pytest.raises(ValueError, match="already ended"):
        engine.tell_run(run["id"], "one more thing")


async def test_the_ceiling_counts_the_whole_job_and_a_job_that_carries_on_keeps_the_notes(engine, monkeypatch):
    monkeypatch.setattr(engine_mod, "RUN_CEILING", 0.6)
    monkeypatch.setattr(engine_mod, "GUARD_CHECK", 0.01)

    class Slow(FakeSession):
        async def ask(self, prompt, on_text, on_tool=None, on_delta=None):
            self.brain.asks.append({"prompt": prompt})
            if REPORT in prompt or "already ran for as long as one run may" in prompt:
                return "done"
            await asyncio.sleep(0.4)  # each turn fits the limit alone; the two together don't
            return "done"
    brain_of(engine, Slow)
    run = engine.start_run(HOME, "Posts", "make 30 posts", source="ken")
    await asyncio.sleep(0.1)
    engine.tell_run(run["id"], "in Portuguese")
    await all_done(engine)
    first = engine._run_row(run["id"])
    assert first["status"] == "failed" and "time ceiling" in first["summary"]
    nxt = next(r for r in engine.list_runs(project=HOME) if r["title"] == "Posts (continued)")
    assert nxt["status"] == "done" and nxt["prompt"].startswith("make 30 posts") and "in Portuguese" in nxt["prompt"]


async def test_a_job_takes_only_so_many_notes_and_a_chat_reply_that_became_a_job_takes_none(engine, monkeypatch):
    monkeypatch.setattr(engine_mod, "TELL_LIMIT", 2)
    run = engine.start_run(HOME, "Reel", "edit the video", source="ken")
    engine.tell_run(run["id"], "one")
    engine.tell_run(run["id"], "two")
    with pytest.raises(ValueError, match="already got 2 notes"):
        engine.tell_run(run["id"], "three")
    await all_done(engine)
    assert "three" not in job_asks(engine)[0]
    # A run with no job session of its own (the chat's reply carried on in the background) says so instead of
    # keeping a note nobody will read.
    engine.db.execute("INSERT INTO runs (id, project, title, prompt, source, status, created, started, activity) "
                      "VALUES ('handed1', ?, 'Long reply', '', 'you', 'running', ?, ?, '')", (HOME, time.time(), time.time()))
    with pytest.raises(ValueError, match="can't take a note"):
        engine.tell_run("handed1", "hello")
    assert not engine.run_notes


LIMIT = "You've hit your Fable limit · resets Dec 29 at 9am (Europe/Lisbon). Switch to another model to continue."


async def test_a_job_paused_at_a_usage_limit_keeps_the_note_for_when_it_resumes(engine):
    class Limited(FakeSession):
        async def ask(self, prompt, on_text, on_tool=None, on_delta=None):
            self.brain.asks.append({"prompt": prompt})
            if REPORT not in prompt and len(job_asks(engine)) == 1:
                raise RuntimeError(LIMIT)  # the plan's limit ends the first try
            return "done in Portuguese"
    brain_of(engine, Limited)
    run = engine.start_run(HOME, "Posts", "make 30 posts", source="ken")
    await all_done(engine)
    paused = engine._run_row(run["id"])
    assert paused["status"] == "paused"
    assert request(engine, "tell-paused.json", type="tell", run=run["id"], text="in Portuguese") is None
    row = engine._run_row(run["id"])
    assert row["status"] == "paused" and row["resume_at"] == paused["resume_at"]  # still paused, still due then
    assert row["activity"] == paused["activity"]  # its card still says when it resumes
    assert row["prompt"].startswith("make 30 posts") and "in Portuguese" in row["prompt"]
    assert not engine.run_notes  # nothing waits for a session that isn't there
    assert "told   in Portuguese" in engine.job_logs.read(run["id"])
    engine.resume_run(run["id"])
    await all_done(engine)
    resumed = job_asks(engine)[-1]
    assert "This is a resume" in resumed and "make 30 posts" in resumed and "in Portuguese" in resumed
    assert engine._run_row(run["id"])["status"] == "done"
    # Cancelled while paused, it has ended: a note is refused like one for any finished job.
    brain_of(engine, type("Always", (FakeSession,), {"ask": _always_limited}))
    gone = engine.start_run(HOME, "Reel", "edit the video", source="ken")
    await all_done(engine)
    await engine.stop_run(gone["id"])
    with pytest.raises(ValueError, match="already ended"):
        engine.tell_run(gone["id"], "one more thing")


async def _always_limited(self, prompt, on_text, on_tool=None, on_delta=None):
    self.brain.asks.append({"prompt": prompt})
    if REPORT in prompt:
        return "told them"
    raise RuntimeError(LIMIT)


async def test_a_note_that_reaches_nobody_comes_back_to_the_chat(engine):
    run = engine.start_run(HOME, "Reel", "edit the video", source="ken")
    await all_done(engine)
    assert request(engine, "a.json", type="tell", run=run["id"], text="show live pace on the screen")
    await all_done(engine)
    back = [a["prompt"] for a in engine.brain.asks if "did not reach it" in a["prompt"]]
    assert len(back) == 1 and "already ended (done)" in back[0] and "show live pace on the screen" in back[0]
    request(engine, "b.json", type="tell", run="nope", text="hello")  # a job that never was: Ken's own chat hears
    await all_done(engine)
    assert len([a for a in engine.brain.asks if "did not reach it" in a["prompt"] and "'nope'" in a["prompt"]]) == 1


async def test_a_refused_note_still_reaches_them_when_ken_cannot_answer(engine, monkeypatch):
    async def down(*a, **k):
        raise RuntimeError("the AI is down")
    monkeypatch.setattr(engine, "send_message", down)
    request(engine, "a.json", type="tell", run="nope", text="hello")
    await all_done(engine)
    said = [m["text"] for m in engine.messages(HOME) if m["role"] == "ken"]
    assert any("didn't reach the background job" in t and "'nope'" in t for t in said)
