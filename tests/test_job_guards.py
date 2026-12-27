"""Background jobs: as many run at once as memory has room for, and each runs as long as it is getting somewhere.
What stops one is a guard that measures the thing that went wrong (stalled, spending, looping), with a time ceiling
as the last backstop; the report says which guard and why."""
import asyncio
import time as real_time

import pytest

import engine as engine_mod
import usage
from brains import ClaudeBrain, ClaudeSession, Session
from engine import HOME, Engine
from test_engine import FakeBrain, FakeSession

GB = 2**30
MINUTE, HOUR = 60, 3600


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path, FakeBrain())
    e.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    e.agents_dir.mkdir()
    e.requests_dir.mkdir()
    return e


class Clock:
    """The engine's clock, which a test can move forward: hours pass in milliseconds."""

    def __init__(self):
        self.ahead = 0.0

    def monotonic(self):
        return real_time.monotonic() + self.ahead

    def __getattr__(self, name):
        return getattr(real_time, name)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(engine_mod, "time", c)
    monkeypatch.setattr(engine_mod, "GUARD_CHECK", 0.01)
    return c


def job_that(monkeypatch, work, heard=True):
    """The fake AI does `work(session, on_text)` for a job's brief, and answers "did it" to anything else (the report).
    `heard`: it has started answering, as a real one has within seconds."""
    usual = FakeSession.ask
    sessions = []

    async def ask(self, prompt, on_text, on_tool=None, on_delta=None):
        if "(Your background job" in prompt:
            return await usual(self, prompt, on_text, on_tool, on_delta)
        self.brain.asks.append({"prompt": prompt, "system": self.system(), "cwd": self.cwd})
        sessions.append(self)
        self.heard = heard
        return await work(self, on_text)

    monkeypatch.setattr(FakeSession, "ask", ask)
    return sessions


async def all_done(engine):
    for _ in range(300):
        await asyncio.sleep(0.02)
        if all(t.done() for t in list(engine.run_tasks.values()) + list(engine._bg)):
            await asyncio.sleep(0.02)
            if all(t.done() for t in list(engine.run_tasks.values()) + list(engine._bg)):
                return
    raise AssertionError("still running")


def statuses(engine, runs):
    return [engine._run_row(r["id"])["status"] for r in runs]


def report(engine) -> str:
    """What Ken was told when the job ended."""
    return next(a["prompt"] for a in engine.brain.asks if "(Your background job" in a["prompt"])


# ---- how many run at once: memory decides, never a set number

def a_computer(monkeypatch, available: float, ken: float = 1 * GB, load: float = 0.5):
    monkeypatch.setattr(usage.sys, "platform", "linux")
    monkeypatch.setattr(usage.os, "getloadavg", lambda: (load, 0, 0), raising=False)
    monkeypatch.setattr(usage.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(usage, "ken_memory", lambda root=None: ken)
    monkeypatch.setattr(usage, "memory", lambda: {"total": 16 * GB, "available": available})


async def gated_jobs(engine, monkeypatch, n):
    monkeypatch.setattr(engine_mod, "ROOM_CHECK", 0.01)
    gate = asyncio.Event()

    async def work(session, on_text):
        await gate.wait()
        return "done"
    job_that(monkeypatch, work)
    return gate, [engine.start_run(HOME, f"Job {i}", f"job {i}", source="ken") for i in range(n)]


async def test_four_light_jobs_run_side_by_side_when_memory_is_fine(engine, monkeypatch):
    a_computer(monkeypatch, available=8 * GB)
    gate, runs = await gated_jobs(engine, monkeypatch, 4)
    await asyncio.sleep(0.3)
    assert statuses(engine, runs) == ["running"] * 4
    gate.set()
    await all_done(engine)
    assert statuses(engine, runs) == ["done"] * 4


async def test_a_job_waits_when_memory_is_tight_and_starts_when_it_frees_up(engine, monkeypatch):
    a_computer(monkeypatch, available=0.6 * GB)  # not enough for another job with as much again to spare
    gate, runs = await gated_jobs(engine, monkeypatch, 2)
    await asyncio.sleep(0.3)
    assert statuses(engine, runs) == ["running", "queued"]  # the first always starts
    assert engine._run_row(runs[1]["id"])["activity"] == "waiting to start"
    a_computer(monkeypatch, available=8 * GB)
    await asyncio.sleep(0.3)
    assert statuses(engine, runs) == ["running", "running"]
    gate.set()
    await all_done(engine)


def test_a_mac_in_yellow_still_has_room_while_memory_is_free(monkeypatch):
    """A 16 GB Mac sits at memory pressure "warning" for hours with gigabytes free: that used to mean no third job."""
    a_computer(monkeypatch, available=4 * GB)
    monkeypatch.setattr(usage.sys, "platform", "darwin")
    level = [2]
    monkeypatch.setattr(usage, "_mac_pressure", lambda: level[0])
    assert usage.room_for_more(2)
    monkeypatch.setattr(usage, "memory", lambda: {"total": 16 * GB, "available": 0.5 * GB})
    assert not usage.room_for_more(2)  # yellow and really short
    level[0] = 1
    assert usage.room_for_more(2)  # green: macOS says there's room, nothing to measure
    monkeypatch.setattr(usage, "memory", lambda: {"total": 16 * GB, "available": 8 * GB})
    level[0] = 4
    assert not usage.room_for_more(2)  # red: never


def test_memory_comes_before_the_processors(monkeypatch):
    a_computer(monkeypatch, available=8 * GB, load=10)  # more waiting than its 8 cores, but jobs mostly wait on the AI
    assert usage.room_for_more(3)
    a_computer(monkeypatch, available=8 * GB, load=16)  # swamped
    assert not usage.room_for_more(3)
    a_computer(monkeypatch, available=8 * GB, ken=0.1 * GB)
    assert usage.room_for_more(20)  # no number is too many while there's room
    a_computer(monkeypatch, available=0.9 * GB, ken=0.1 * GB)
    assert not usage.room_for_more(1)  # a job is never taken to need less than JOB_FLOOR


def test_ken_is_told_what_really_happens(engine):
    told = engine.system(HOME)
    assert "As many run at once as this computer's memory has room for" in told
    assert "it is stopped only when it stalls, goes in circles or uses up its budget" in told
    assert "Up to 2" not in told and "after an hour" not in told


# ---- how long one runs: as long as it's getting somewhere

async def test_a_job_that_keeps_working_for_two_hours_is_not_stopped(engine, monkeypatch, clock):
    async def work(session, on_text):
        for step in range(13):  # a step every ten minutes: 2 hours 10 minutes of work
            session.last_activity = clock.monotonic()
            await on_text(f"step {step}")
            await asyncio.sleep(0.03)
            clock.ahead += 10 * MINUTE
        session.last_activity = clock.monotonic()
        return "All 13 steps done."
    job_that(monkeypatch, work)
    run = engine.start_run(HOME, "Long job", "long", source="ken")
    await all_done(engine)
    row = engine._run_row(run["id"])
    assert clock.ahead >= 2 * HOUR and row["status"] == "done" and row["summary"] == "All 13 steps done."
    assert [r["title"] for r in engine.list_runs(project=HOME)] == ["Long job"]  # one run, never restarted


async def test_a_silent_job_is_stopped_at_the_stall_time(engine, monkeypatch, clock):
    async def work(session, on_text):
        session.last_activity = clock.monotonic()
        await on_text("Opening the page")
        await asyncio.sleep(30)  # and then nothing
    job_that(monkeypatch, work)
    run = engine.start_run(HOME, "Stuck", "stuck", source="ken")
    await asyncio.sleep(0.1)
    clock.ahead += 14 * MINUTE
    await asyncio.sleep(0.1)
    assert engine._run_row(run["id"])["status"] == "running"  # quiet, but not for long enough
    clock.ahead += 2 * MINUTE
    await all_done(engine)
    row = engine._run_row(run["id"])
    assert row["status"] == "failed"
    assert row["summary"].startswith("Stopped because it stalled: nothing happened for 15 minutes.")
    assert "Last thing it said: Opening the page" in row["summary"]
    assert "Stopped because it stalled" in report(engine)  # Ken is told which guard, to tell them
    assert [r["title"] for r in engine.list_runs(project=HOME)] == ["Stuck"]  # a stalled job doesn't carry on


async def test_an_ai_that_never_answers_is_still_its_own_failure_not_a_stall(engine, monkeypatch, clock):
    async def work(session, on_text):
        await asyncio.sleep(30)  # asked, and not a word back
    job_that(monkeypatch, work, heard=False)
    run = engine.start_run(HOME, "Asked", "asked", source="ken")
    await asyncio.sleep(0.1)
    clock.ahead += 3 * MINUTE
    await all_done(engine)
    assert engine._run_row(run["id"])["summary"].startswith("Failed: ")


async def test_the_ceiling_stops_a_job_that_never_ends_and_it_carries_on_once(engine, monkeypatch, clock):
    async def work(session, on_text):
        await on_text("Made 40 of 500")
        await asyncio.sleep(30)
    sessions = job_that(monkeypatch, work)

    def later(hours):  # busy the whole time: the AI was heard from a moment ago
        clock.ahead += hours * HOUR
        for s in sessions:
            s.last_activity = clock.monotonic()

    first = engine.start_run(HOME, "Catalogue", "make 500", source="ken")
    await asyncio.sleep(0.1)
    later(7.9)
    await asyncio.sleep(0.1)
    assert engine._run_row(first["id"])["status"] == "running"
    later(0.2)
    for _ in range(100):
        await asyncio.sleep(0.02)
        if len(sessions) == 2:
            break
    row = engine._run_row(first["id"])
    assert row["summary"].startswith("Stopped at the time ceiling: it had been working for 8 hours")
    nxt = next(r for r in engine.list_runs(project=HOME) if r["id"] != first["id"])
    assert nxt["title"] == "Catalogue (continued)" and "Made 40 of 500" in nxt["prompt"] and "Don't start over" in nxt["prompt"]
    assert not [a for a in engine.brain.asks if "(Your background job" in a["prompt"]]  # carrying on is quiet
    later(8.1)  # and the second run reaches it too: that's the end
    await all_done(engine)
    assert sorted(r["title"] for r in engine.list_runs(project=HOME)) == ["Catalogue", "Catalogue (continued)"]
    assert "Stopped at the time ceiling" in report(engine)


async def test_the_spending_guard_asks_a_job_to_wrap_up_then_stops_it(engine, monkeypatch, clock):
    monkeypatch.setattr(engine_mod, "RUN_BUDGET", 1_000_000)
    told = []

    async def steer(self, prompt, taken=None):
        told.append(prompt)
        return True
    monkeypatch.setattr(FakeSession, "steer", steer, raising=False)

    async def work(session, on_text):
        await on_text("Trying another way")
        while True:
            session.last_activity = clock.monotonic()
            await asyncio.sleep(0.01)
    sessions = job_that(monkeypatch, work)
    run = engine.start_run(HOME, "Busy", "busy", source="ken")
    await asyncio.sleep(0.1)
    sessions[0].work_tokens = 700_000
    await asyncio.sleep(0.1)
    assert not told and engine._run_row(run["id"])["status"] == "running"
    sessions[0].work_tokens = 850_000
    await asyncio.sleep(0.1)
    assert len(told) == 1 and "80% of its budget of 1 million tokens" in told[0] and "Wrap up now" in told[0]
    assert engine._run_row(run["id"])["status"] == "running"  # told once, and left to finish
    sessions[0].work_tokens = 1_000_000
    await all_done(engine)
    row = engine._run_row(run["id"])
    assert row["status"] == "failed" and len(told) == 1
    assert row["summary"].startswith("Stopped by the spending guard: it used its whole budget of 1 million tokens")
    assert "Stopped by the spending guard" in report(engine)
    assert [r["title"] for r in engine.list_runs(project=HOME)] == ["Busy"]


async def test_a_job_that_wraps_up_when_asked_finishes_normally(engine, monkeypatch, clock):
    monkeypatch.setattr(engine_mod, "RUN_BUDGET", 1_000_000)
    asked = asyncio.Event()

    async def steer(self, prompt, taken=None):
        asked.set()
        return True
    monkeypatch.setattr(FakeSession, "steer", steer, raising=False)

    async def work(session, on_text):
        session.work_tokens = 900_000
        await asked.wait()
        return "Did 6 of 10. Left: the last 4."
    job_that(monkeypatch, work)
    run = engine.start_run(HOME, "Busy", "busy", source="ken")
    await all_done(engine)
    row = engine._run_row(run["id"])
    assert row["status"] == "done" and row["summary"] == "Did 6 of 10. Left: the last 4."


async def test_the_same_step_over_and_over_is_stopped_as_a_loop(engine, monkeypatch, clock):
    async def work(session, on_text):
        for i in range(29):
            session._step("Bash", {"command": "npm test"})
        session._step("Bash", {"command": "git status"})  # something else: the count starts again
        await asyncio.sleep(0.1)
        assert session.same_steps == 1
        for i in range(30):
            session._step("Bash", {"command": "npm test"})
        await asyncio.sleep(30)
    job_that(monkeypatch, work)
    run = engine.start_run(HOME, "Fix the tests", "fix", source="ken")
    await all_done(engine)
    row = engine._run_row(run["id"])
    assert row["status"] == "failed"
    assert row["summary"] == "Stopped because it was going in circles: it did the very same step 30 times in a row."
    assert "going in circles" in report(engine)


async def test_their_stop_still_works_under_the_guards(engine, monkeypatch, clock):
    async def work(session, on_text):
        await asyncio.sleep(30)
    job_that(monkeypatch, work)
    run = engine.start_run(HOME, "Long", "long", source="ken")
    await asyncio.sleep(0.1)
    await engine.stop_run(run["id"], by="you")
    await all_done(engine)
    assert engine._run_row(run["id"])["status"] == "stopped"
    assert engine.messages(HOME)[-1]["text"] == '■ You stopped the background job "Long".'
    assert not [a for a in engine.brain.asks if "(Your background job" in a["prompt"]]  # no report, as before


async def test_a_guard_set_to_zero_is_off(engine, monkeypatch, clock):
    for name in ("RUN_STALL", "RUN_BUDGET", "RUN_LOOP", "RUN_CEILING"):
        monkeypatch.setattr(engine_mod, name, 0)

    async def work(session, on_text):
        session.last_activity = clock.monotonic()
        session.work_tokens = 10**12
        for _ in range(100):
            session._step("Bash", {"command": "npm test"})
        clock.ahead += 100 * HOUR
        await asyncio.sleep(0.1)
        return "Done anyway."
    job_that(monkeypatch, work)
    run = engine.start_run(HOME, "Free", "free", source="ken")
    await all_done(engine)
    assert engine._run_row(run["id"])["status"] == "done"


def test_the_guards_can_be_set_in_the_environment(monkeypatch):
    monkeypatch.setenv("KEN_JOB_STALL_MINUTES", "30")
    monkeypatch.setenv("KEN_JOB_MAX_HOURS", "not a number")
    assert engine_mod._setting("KEN_JOB_STALL_MINUTES", 15) == 30
    assert engine_mod._setting("KEN_JOB_MAX_HOURS", 8) == 8
    assert engine_mod._setting("KEN_JOB_NOT_SET", 7) == 7
    assert (engine_mod._span(15 * MINUTE), engine_mod._span(HOUR), engine_mod._span(8 * HOUR)) == ("15 minutes", "1 hour", "8 hours")


# ---- what the guards read: counted while the AI works, not when the job ends

def test_tokens_are_weighed_by_what_they_cost():
    assert usage.weighed(input=100) == 100
    assert usage.weighed(output=100) == 500
    assert usage.weighed(cache_read=1000) == 100
    assert usage.weighed(100, 10, 1000, 100) == 100 + 50 + 100 + 125


def test_a_repeated_step_is_counted_and_a_different_one_starts_again():
    s = Session()
    for _ in range(3):
        s._step("Bash", {"command": "ls", "description": "List"})
    assert s.same_steps == 3
    s._step("Bash", {"description": "List", "command": "ls"})  # the same input, whatever its order
    assert s.same_steps == 4
    s._step("Bash", {"command": "ls -la"})
    assert s.same_steps == 1
    s._step("Read", {"command": "ls -la"})
    assert s.same_steps == 1


async def test_claude_counts_tokens_and_steps_as_they_happen():
    """Claude Code gives a turn's totals only when the turn ends, which for a job is when the job ends. Each AI call
    says what it used as it's made, and a helper says its running total: those are what the spending guard reads."""
    from claude_agent_sdk import AssistantMessage, ResultMessage, SystemMessage, ToolUseBlock
    from claude_agent_sdk.types import StreamEvent
    seen = []

    class Client:
        async def query(self, prompt):
            pass

        async def receive_messages(self):
            ev = lambda e: StreamEvent(uuid='u', session_id='s', event=e, parent_tool_use_id=None)
            for _ in range(2):
                yield ev({'type': 'message_start', 'message': {'usage': {
                    'input_tokens': 10, 'cache_read_input_tokens': 1000, 'cache_creation_input_tokens': 100, 'output_tokens': 2}}})
                yield AssistantMessage(content=[ToolUseBlock(id='t', name='Bash', input={'command': 'npm test'})], model='m')
                yield ev({'type': 'message_delta', 'usage': {'input_tokens': 10, 'output_tokens': 40}})
                seen.append((session.work_tokens, session.same_steps))
            note = lambda total: SystemMessage(subtype='task_notification', data={'task_id': 'a1', 'usage': {'total_tokens': total}})
            yield SystemMessage(subtype='task_progress', data={'task_id': 'a1', 'usage': {'total_tokens': 3000}})
            yield note(5000)
            yield note(5000)  # said twice: counted once
            seen.append((session.work_tokens, session.same_steps))
            yield ResultMessage(subtype='success', duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id='s', result='Done')

    session = ClaudeSession(ClaudeBrain(), '.', '', None)
    session.client, session.model = Client(), ''

    async def on_text(text):
        pass

    await session.ask('go', on_text)
    call = 10 + 0.1 * 1000 + 1.25 * 100 + 5 * 40
    assert seen == [(call, 1), (2 * call, 2), (2 * call + 5000, 2)]
