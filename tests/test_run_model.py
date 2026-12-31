"""A background job may ask for its own model ("model" in the run request): a cheaper one for long mechanical work.
Only a model the account offers is used; anything else runs on the chat's model. The chat's model never changes."""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine import HOME, Engine  # noqa: E402
from test_engine import FakeBrain, FakeSession, settle  # noqa: E402

CHAT, CHEAP = "claude-big-1", "claude-small-1"
JOBS = ("scrape it", "think hard")


class ModelBrain(FakeBrain):
    """Notes the model each job ran on (`models`) and the one Ken's own chat turns ran on (`chat`): a job that ends
    is followed by a chat turn where Ken reports it."""

    def __init__(self):
        super().__init__()
        self.models, self.chat = [], []

    def session(self, **kw):
        session = FakeSession(self, kw["cwd"], kw["system"], kw.get("resume"), kw.get("model_fn"), kw.get("mcp_fn"), kw.get("env_fn"))
        ask = session.ask

        async def noting(prompt, on_text, on_tool=None, on_delta=None):
            (self.models if prompt in JOBS else self.chat).append(session.model_fn())
            return await ask(prompt, on_text, on_tool, on_delta)

        session.ask = noting
        return session


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path, ModelBrain())
    e.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    e.agents_dir.mkdir()
    (tmp_path / "model").write_text(CHAT + "\n")  # the chat's own pick

    async def choices(backend):
        return [CHAT, CHEAP] if backend != "codex" else ["gpt-big", "gpt-small"]

    e.model_choices = choices
    return e


async def reported(engine, turns):
    """Wait for Ken's chat turns. `settle` returns when the job itself has ended; Ken's turn reporting it starts after
    that, on its own, so on a busy machine it may not have run yet."""
    for _ in range(250):
        if len(engine.brain.chat) >= turns:
            return
        await asyncio.sleep(0.02)


def started(engine, rid):
    return next(ev for ev in engine.get_run(rid)["events"] if ev["type"] == "run.started")


async def test_a_job_runs_on_the_model_it_asked_for(engine):
    engine.handle_request({"type": "run", "title": "Scrape", "prompt": "scrape it", "model": CHEAP})
    await settle(engine)
    run = engine.list_runs(project=HOME)[0]
    assert run["status"] == "done" and engine.brain.models == [CHEAP]
    assert started(engine, run["id"])["model"] == CHEAP  # recorded, for screens to show
    assert not engine.run_models
    # Only that job: the chat's model and its saved pick are as they were, and so is the next job.
    assert engine.model_for(HOME) == CHAT and (engine.home / "model").read_text().strip() == CHAT
    await engine.send_message(HOME, "hello")
    engine.handle_request({"type": "run", "title": "Think", "prompt": "think hard"})
    await settle(engine)
    await reported(engine, 3)  # the first job's report, "hello", the second job's report
    assert engine.brain.models == [CHEAP, CHAT] and set(engine.brain.chat) == {CHAT} and len(engine.brain.chat) == 3
    assert started(engine, engine.list_runs(project=HOME)[0]["id"])["model"] == CHAT


async def test_a_model_the_account_does_not_offer_falls_back(engine):
    engine.handle_request({"type": "run", "title": "Scrape", "prompt": "scrape it", "model": "gpt-small"})
    await settle(engine)
    run = engine.get_run(engine.list_runs(project=HOME)[0]["id"])
    assert run["status"] == "done" and engine.brain.models == [CHAT]  # it still ran, on the chat's model
    assert started(engine, run["id"]) | {"model": CHAT, "asked": "gpt-small"} == started(engine, run["id"])
    said = f"Model gpt-small isn't available, using {CHAT}"
    assert said in [ev.get("text") for ev in run["events"] if ev["type"] == "run.tool"]
    assert engine.model_for(HOME) == CHAT


async def test_no_model_list_falls_back(engine):
    engine.model_choices = None
    run = engine.start_run(HOME, "Scrape", "scrape it", model=CHEAP)
    await settle(engine)
    assert engine._run_row(run["id"])["status"] == "done" and engine.brain.models == [CHAT]

    async def broken(backend):
        raise OSError("offline")

    engine.model_choices = broken
    run = engine.start_run(HOME, "Scrape", "scrape it", model=CHEAP)
    await settle(engine)
    assert engine._run_row(run["id"])["status"] == "done" and engine.brain.models == [CHAT, CHAT]


async def test_codex_jobs_pick_from_the_codex_list(engine):
    engine.brain.name = "codex"
    engine.handle_request({"type": "run", "title": "Scrape", "prompt": "scrape it", "model": "gpt-small"})
    await settle(engine)
    engine.handle_request({"type": "run", "title": "Scrape", "prompt": "scrape it", "model": CHEAP})  # a Claude model
    await settle(engine)
    assert engine.brain.models == ["gpt-small", ""]  # the second fell back to the Codex default


async def test_an_agents_job_leaves_the_agents_model_alone(engine):
    pid = engine.create_agent("Writer")["id"]
    engine.update_agent(pid, model=CHAT)
    engine.handle_request({"type": "run", "agent": pid, "title": "Scrape", "prompt": "scrape it", "model": CHEAP})
    await settle(engine)
    assert engine.brain.models == [CHEAP] and engine.get_agent(pid)["model"] == CHAT


async def test_ken_ai_credits_keep_to_their_own_models(engine):
    engine.credits_model = lambda backend: "claude-haiku-5-5"

    async def choices(backend):
        return ["claude-haiku-5-5"]

    engine.model_choices = choices
    engine.handle_request({"type": "run", "title": "Scrape", "prompt": "scrape it", "model": CHEAP})
    await settle(engine)
    assert engine.brain.models == ["claude-haiku-5-5"]


async def test_a_job_stopped_while_waiting_forgets_its_model(engine):
    engine.is_off = lambda: False
    run = engine.start_run(HOME, "Scrape", "scrape it", model=CHEAP)
    engine._set_run(run["id"], status="stopped")
    await settle(engine)
    assert not engine.run_models and engine.brain.models == []


def test_ken_is_told_it_may_pick_a_model(engine):
    assert 'you may add "model" with a cheaper one from your list of available models' in engine.kit(HOME)
