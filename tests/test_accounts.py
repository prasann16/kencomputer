"""More than one Claude account, and a model or AI of its own for a job.

accounts.py keeps each added sign-in in its own folder; the engine gives a session that account's sign-in, moves to
the next account when one hits its usage limit (a chat retries the turn once, a job resumes through the pause hook),
remembers until when each is limited, and says plainly when all are. A run request or a job in jobs.json may carry
"model", "runtime" and "account". Everything here uses made-up tokens and a faked limit message: no real account.
With one account nothing changes.
"""
import os
import stat
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import accounts as accounts_mod  # noqa: E402
import engine as engine_mod  # noqa: E402
from accounts import MAIN, Accounts  # noqa: E402
from engine import HOME, Engine  # noqa: E402
from test_engine import FakeBrain, FakeSession  # noqa: E402
from test_job_guards import all_done  # noqa: E402

MAIN_TOKEN = "sk-ant-oat01-" + "m" * 40
SECOND = "sk-ant-oat01-" + "b" * 40
THIRD = "sk-ant-oat01-" + "c" * 40
LIMIT = "You've hit your limit · resets 9am (Europe/Lisbon). Switch to another model to continue."


class NotingBrain(FakeBrain):
    """Notes what each ask ran with: the sign-in its process would get, its model and which brain it was."""

    def __init__(self, name="claude"):
        super().__init__()
        self.name = name
        self.ran = []
        self.limited: set[str] = set()  # sign-ins that answer with the limit message
        self.limit_as_reply = False

    def session(self, **kw):
        session = FakeSession(self, kw["cwd"], kw["system"], kw.get("resume"), kw.get("model_fn"), kw.get("mcp_fn"), kw.get("env_fn"))
        ask = session.ask

        async def noting(prompt, on_text, on_tool=None, on_delta=None):
            token = session.env_fn().get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
            self.ran.append({"prompt": prompt, "token": token, "model": session.model_fn(), "brain": self.name})
            if token in self.limited and "(Your background job" not in prompt:
                if self.limit_as_reply:
                    await on_text(LIMIT)
                    return LIMIT
                raise RuntimeError(LIMIT)
            return await ask(prompt, on_text, on_tool, on_delta)

        session.ask = noting
        return session


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_mod, "GUARD_CHECK", 0.01)
    monkeypatch.setattr(engine_mod, "ROOM_CHECK", 0.01)
    monkeypatch.setattr(engine_mod.usage, "room_for_more", lambda running: True)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", MAIN_TOKEN)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    claude, codex = NotingBrain("claude"), NotingBrain("codex")
    e = Engine(tmp_path, claude, brains={"claude": claude, "codex": codex})
    e.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    e.agents_dir.mkdir()
    e.requests_dir.mkdir()

    async def choices(backend):
        return ["gpt-big", "gpt-small"] if backend == "codex" else ["claude-big-1", "claude-small-1"]

    e.model_choices = choices
    e.codex = codex
    return e


def jobs(engine, brain=None):
    return [r for r in (brain or engine.brain).ran if "(Your background job" not in r["prompt"]]


def said(engine) -> str:
    return "\n".join(m["text"] for m in engine.messages(HOME))


# ---- the account folders

def test_one_account_is_the_main_one_and_nothing_is_written(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", MAIN_TOKEN)
    acc = Accounts(tmp_path)
    assert acc.ids() == [MAIN] and not acc.several() and acc.current() == MAIN and acc.env() == {}
    assert [a["label"] for a in acc.list()] == ["Main"]
    assert not (tmp_path / "accounts").exists()
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN")
    assert Accounts(tmp_path).ids() == []  # not signed in at all: as before


def test_each_added_account_has_its_own_folder_and_its_token_is_never_listed(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", MAIN_TOKEN)
    acc = Accounts(tmp_path)
    added = acc.add("  Work  ", f"here it is: {SECOND}\n")
    folder = tmp_path / "accounts" / "claude" / added["id"]
    assert (folder / "token").read_text().strip() == SECOND
    assert stat.S_IMODE((folder / "token").stat().st_mode) == 0o600 and stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert added["label"] == "Work" and acc.several() and acc.ids() == [MAIN, added["id"]]
    assert "sk-ant" not in repr(acc.list()) and SECOND not in (folder / "account.json").read_text()
    assert acc.env(added["id"]) == {"CLAUDE_CODE_OAUTH_TOKEN": SECOND, "ANTHROPIC_API_KEY": ""}
    assert acc.find("work") == added["id"] and acc.find("main") == MAIN and acc.find("nope") is None
    for bad, why in ((SECOND, "already"), (MAIN_TOKEN, "already"), ("hello", "isn’t a Claude token")):
        with pytest.raises(ValueError, match=why) as e:
            acc.add("Other", bad)
        assert "sk-ant-oat01" not in str(e.value)
    with pytest.raises(ValueError, match="name"):
        acc.add("WORK", THIRD)
    acc.rename(MAIN, "Personal")
    assert acc.label(MAIN) == "Personal" and not (tmp_path / "accounts/claude/main/token").exists()
    acc.use(added["id"])
    assert acc.current() == added["id"]
    acc.remove(added["id"])
    assert not folder.exists() and acc.ids() == [MAIN] and acc.current() == MAIN
    for bad in (MAIN, "../..", "nope"):
        with pytest.raises(ValueError):
            acc.remove(bad)


def test_limits_are_remembered_per_account_until_they_reset(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", MAIN_TOKEN)
    acc = Accounts(tmp_path)
    b, c = acc.add("B", SECOND)["id"], acc.add("C", THIRD)["id"]
    now = time.time()
    acc.mark_limited(MAIN, now + 600)
    assert acc.available() == [b, c] and acc.next_after(MAIN) == b and acc.next_after(c) == b
    acc.mark_limited(b, now + 300)
    assert acc.next_after(MAIN) == c and acc.next_after(b) == c
    acc.mark_limited(c, now + 900)
    assert acc.next_after(MAIN) is None and acc.available() == [] and abs(acc.earliest_reset() - (now + 300)) < 1
    assert Accounts(tmp_path).limited_until(b)  # kept on disk: a restart remembers
    assert acc.available(now + 400) == [b] and acc.limited_until(b, now + 400) == 0  # its reset has passed
    acc.clear_limit(MAIN)
    assert acc.available() == [MAIN]


# ---- a session runs on the account in use

async def test_one_account_runs_exactly_as_before(engine):
    assert engine._session_env(HOME) == engine._session_env(HOME, account="whatever")
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in engine._session_env(HOME)
    engine.handle_request({"type": "run", "title": "One", "prompt": "do one", "account": "Work"})  # no such thing: ignored
    await all_done(engine)
    run = engine.get_run(engine.list_runs(project=HOME)[0]["id"])
    started = next(ev for ev in run["events"] if ev["type"] == "run.started")
    assert run["status"] == "done" and "account" not in started and "runtime" not in started
    assert not (engine.home / "accounts").exists() and engine.run_account == {}
    assert engine.all_limited() == "" and engine.account_limited(HOME, LIMIT) == ""


async def test_a_limit_with_one_account_pauses_as_before_with_no_account_talk(engine):
    engine.brain.limited = {MAIN_TOKEN}
    run = engine.start_run(HOME, "Solo", "do solo", source="ken")
    await all_done(engine)
    row = engine._run_row(run["id"])
    assert row["status"] == "paused" and row["pauses"] == 1 and "account" not in said(engine).lower()
    await engine.send_message(HOME, "hello")
    assert "plan's limit" in said(engine) and "account" not in said(engine).lower()
    assert len([r for r in engine.brain.ran if r["prompt"].endswith("hello")]) == 1  # not retried


async def test_chats_and_jobs_run_on_the_account_in_use_or_the_one_named(engine):
    work = engine.accounts.add("Work", SECOND)["id"]
    await engine.send_message(HOME, "hello")
    assert engine.brain.ran[-1]["token"] == MAIN_TOKEN
    engine.handle_request({"type": "run", "title": "Named", "prompt": "do named", "account": "work"})
    engine.handle_request({"type": "run", "title": "Usual", "prompt": "do usual"})
    engine.handle_request({"type": "run", "title": "Typo", "prompt": "do typo", "account": "Wrok"})
    await all_done(engine)
    by = {r["prompt"]: r["token"] for r in jobs(engine)}
    assert (by["do named"], by["do usual"], by["do typo"]) == (SECOND, MAIN_TOKEN, MAIN_TOKEN)
    named = next(r for r in engine.list_runs(project=HOME) if r["title"] == "Named")
    started = next(ev for ev in engine.get_run(named["id"])["events"] if ev["type"] == "run.started")
    assert started["account"] == "Work" and named["account"] == "Work"
    typo = next(r for r in engine.list_runs(project=HOME) if r["title"] == "Typo")
    assert 'No account called "Wrok"' in engine.job_logs.read(typo["id"])
    assert engine.accounts.current() == MAIN  # naming an account for a job doesn't move the chat
    engine.accounts.use(work)
    engine._drop_sessions()
    await engine.send_message(HOME, "again")
    assert engine.brain.ran[-1]["token"] == SECOND
    assert SECOND not in said(engine) and SECOND not in engine.job_logs.read(named["id"])


# ---- moving on at a usage limit

async def test_a_chat_turn_that_hits_the_limit_moves_on_and_is_retried_once(engine):
    work = engine.accounts.add("Work", SECOND)["id"]
    engine.brain.limited = {MAIN_TOKEN}
    assert await engine.send_message(HOME, "hello")
    turns = [r for r in engine.brain.ran if r["prompt"].endswith("hello")]
    assert [t["token"] for t in turns] == [MAIN_TOKEN, SECOND]
    assert engine.accounts.current() == work and engine.accounts.limited_until(MAIN)
    assert 'Your "Main" Claude account hit its limit, so I moved to "Work".' in said(engine)
    assert "did it" in said(engine) and "plan's limit" not in said(engine)
    await engine.send_message(HOME, "next")  # the limited one is skipped from then on
    assert engine.brain.ran[-1]["token"] == SECOND


async def test_the_limit_message_arriving_as_the_reply_counts_too(engine):
    engine.accounts.add("Work", SECOND)
    engine.brain.limited, engine.brain.limit_as_reply = {MAIN_TOKEN}, True
    assert await engine.send_message(HOME, "hello")
    assert [t["token"] for t in engine.brain.ran if t["prompt"].endswith("hello")] == [MAIN_TOKEN, SECOND]
    assert 'moved to "Work"' in said(engine)


async def test_all_accounts_limited_says_so_with_the_earliest_reset(engine):
    work = engine.accounts.add("Work", SECOND)["id"]
    engine.brain.limited = {MAIN_TOKEN, SECOND}
    engine.accounts.mark_limited(work, time.time() + 1800)
    assert not await engine.send_message(HOME, "hello")
    assert len([r for r in engine.brain.ran if r["prompt"].endswith("hello")]) == 1  # nowhere to retry
    line = engine.all_limited()
    assert line.startswith("All your Claude accounts are at their limit. The first one opens again at ")
    assert line in said(engine) and engine.accounts.available() == []


async def test_a_job_that_hits_the_limit_resumes_on_the_next_account(engine):
    work = engine.accounts.add("Work", SECOND)["id"]
    engine.brain.limited = {MAIN_TOKEN}
    run = engine.start_run(HOME, "Build it", "the brief", source="ken")
    await all_done(engine)
    row = engine._run_row(run["id"])
    assert row["status"] == "done" and row["pauses"] == 1
    tried = [r for r in jobs(engine) if r["prompt"].endswith("the brief")]
    assert [t["token"] for t in tried] == [MAIN_TOKEN, SECOND] and "This is a resume" in tried[1]["prompt"]
    assert engine.accounts.current() == work
    assert 'so I moved to "Work". "Build it" carries on there now.' in said(engine)
    assert "Resuming on another account" in engine.job_logs.read(run["id"])
    assert engine.run_account == {} and engine.run_moves == {}


async def test_a_job_goes_round_every_account_then_waits_for_the_earliest_reset(engine):
    engine.accounts.add("B", SECOND)
    engine.accounts.add("C", THIRD)
    engine.brain.limited = {MAIN_TOKEN, SECOND, THIRD}
    run = engine.start_run(HOME, "Round", "the brief", source="ken")
    await all_done(engine)
    row = engine._run_row(run["id"])
    tried = [r["token"] for r in jobs(engine) if r["prompt"].endswith("the brief")]
    assert tried == [MAIN_TOKEN, SECOND, THIRD]  # each once, and moving on is not a failed try
    assert row["status"] == "paused" and row["pauses"] == 3
    assert abs(row["resume_at"] - engine.accounts.earliest_reset()) < 1
    assert 'All your Claude accounts are at their limit. The first one opens again at' in said(engine)
    assert '"Round" picks up then.' in said(engine)


async def test_a_job_skips_an_account_known_to_be_limited(engine):
    engine.accounts.add("Work", SECOND)
    engine.accounts.mark_limited(MAIN, time.time() + 3600)
    run = engine.start_run(HOME, "Skip", "do skip", source="ken")
    await all_done(engine)
    assert [r["token"] for r in jobs(engine)] == [SECOND]
    assert '"Main" is at its limit, using "Work"' in engine.job_logs.read(run["id"])


# ---- a model and an AI of its own for a job

async def test_a_run_request_may_name_its_runtime_and_model(engine):
    engine.usable_brains = lambda: ["claude", "codex"]
    engine.handle_request({"type": "run", "title": "Other", "prompt": "do other", "runtime": "Codex", "model": "gpt-small"})
    await all_done(engine)
    assert [(r["brain"], r["model"]) for r in jobs(engine, engine.codex)] == [("codex", "gpt-small")]
    assert jobs(engine) == [] and engine.backend(HOME) == "claude"  # the chat stays where it was
    run = engine.get_run(engine.list_runs(project=HOME)[0]["id"])
    started = next(ev for ev in run["events"] if ev["type"] == "run.started")
    assert (started["runtime"], started["model"], run["runtime"], run["model"]) == ("codex", "gpt-small", "codex", "gpt-small")


async def test_a_runtime_that_is_unknown_or_not_connected_falls_back_and_is_logged(engine):
    engine.usable_brains = lambda: ["claude"]
    for asked, word in (("codex", "ChatGPT isn't connected, using Claude"), ("gemini", "gemini isn't connected, using Claude")):
        run = engine.handle_request({"type": "run", "title": asked, "prompt": f"do {asked}", "runtime": asked,
                                     "model": "claude-small-1"})
        await all_done(engine)
        assert engine._run_row(run["id"])["status"] == "done" and word in engine.job_logs.read(run["id"])
    assert [(r["brain"], r["model"]) for r in jobs(engine)] == [("claude", "claude-small-1")] * 2
    assert engine.codex.ran == []


async def test_a_standing_job_may_name_its_model_runtime_and_account(engine):
    engine.usable_brains = lambda: ["claude", "codex"]
    (engine.home / "model").write_text("claude-big-1\n")
    await engine.run_job(HOME, "file the notes", job={"name": "filing"}, model="claude-small-1")
    await engine.run_job(HOME, "think", job={"name": "thinking"})
    await engine.run_job(HOME, "typo", job={"name": "typo"}, model="claude-tiny-9", runtime="llama")
    assert [r["model"] for r in engine.brain.ran] == ["claude-small-1", "claude-big-1", "claude-big-1"]
    await engine.run_job(HOME, "elsewhere", job={"name": "elsewhere"}, runtime="codex", model="gpt-small")
    assert [(r["brain"], r["model"]) for r in engine.codex.ran] == [("codex", "gpt-small")]
    engine.accounts.add("Work", SECOND)
    await engine.run_job(HOME, "on work", job={"name": "on-work"}, account="Work")
    assert engine.brain.ran[-1]["token"] == SECOND and engine.accounts.current() == MAIN


async def test_a_standing_job_at_the_limit_moves_on_and_runs_once_more(engine):
    engine.accounts.add("Work", SECOND)
    engine.brain.limited = {MAIN_TOKEN}
    await engine.run_job(HOME, "the brief", job={"name": "brief"})
    assert [r["token"] for r in engine.brain.ran] == [MAIN_TOKEN, SECOND]
    last = engine.messages(HOME)[-1]["text"]
    assert 'moved to "Work"' in last and "did it" in last


def test_jobs_json_fields_reach_the_engine():
    import bot

    assert bot.job_runs_on({"name": "x", "prompt": "p", "model": " claude-small-1 ", "runtime": "codex", "account": 3}) == {
        "model": "claude-small-1", "runtime": "codex"}
    assert bot.job_runs_on({"name": "x", "prompt": "p"}) == {}
    assert '"runtime"' in bot.SYSTEM_PROMPT and "cheaper model" in bot.SYSTEM_PROMPT


# ---- Settings: the accounts API, and the model on the jobs screen

async def test_the_app_adds_names_uses_and_removes_accounts_without_ever_seeing_a_token(engine, aiohttp_client, monkeypatch):
    import onboarding
    from web import WebApp

    checked = []

    async def check(token="", api_key=""):
        checked.append(token)
        return "Claude didn’t accept that. Check you copied all of it and try again." if token == THIRD else ""
    monkeypatch.setattr(onboarding, "check_claude", check)
    app = WebApp(engine, engine.home)
    client = await aiohttp_client(app.build())
    await client.get(f"/login?token={app.token}", allow_redirects=False)
    assert [a["label"] for a in (await (await client.get("/api/accounts")).json())["accounts"]] == ["Main"]
    r = await client.post("/api/accounts", json={"action": "add", "label": "Work", "token": SECOND})
    body = await r.text()
    assert r.status == 200 and "sk-ant" not in body
    work = next(a for a in (await r.json())["accounts"] if a["label"] == "Work")
    r = await client.post("/api/accounts", json={"action": "add", "label": "Bad", "token": THIRD})  # Anthropic says no
    assert r.status == 400 and "sk-ant" not in await r.text() and len(engine.accounts.ids()) == 2
    assert (await client.post("/api/accounts", json={"action": "add", "label": "x", "token": "nope"})).status == 400
    assert (await client.post("/api/accounts", json={"action": "rename", "id": work["id"], "label": "Side"})).status == 200
    engine.accounts.mark_limited(work["id"], time.time() + 600)
    r = await client.post("/api/accounts", json={"action": "use", "id": work["id"]})
    listed = {a["label"]: a for a in (await r.json())["accounts"]}
    assert listed["Side"]["current"] and not listed["Side"]["limited_until"] and not listed["Main"]["current"]
    assert (await client.post("/api/accounts", json={"action": "remove", "id": "main"})).status == 400
    r = await client.post("/api/accounts", json={"action": "remove", "id": work["id"]})
    assert [a["label"] for a in (await r.json())["accounts"]] == ["Main"] and engine.accounts.current() == MAIN


async def test_a_job_row_says_what_it_ran_on(engine):
    (engine.home / "model").write_text("claude-big-1\n")
    engine.handle_request({"type": "run", "title": "Cheap", "prompt": "do cheap", "model": "claude-small-1"})
    engine.handle_request({"type": "run", "title": "Usual", "prompt": "do usual"})
    await all_done(engine)
    assert {r["title"]: r["ran_on"] for r in engine.list_runs(project=HOME)} == {"Cheap": "claude-small-1", "Usual": "claude-big-1"}
