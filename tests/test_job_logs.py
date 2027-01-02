"""Job logs, job state, and jobs paused at a usage limit.

Every background job and scheduled job writes a full log as it works (joblogs), with secrets hidden, a size cap and
pruning, plus a state file saying where it got to. A job that ends because the AI plan hit its usage limit is paused,
not failed: it resumes by itself after the reset with its brief and a note on where its log is, can be resumed now or
cancelled, and stops (telling them) after the third pause. Jobs that finish normally are unchanged apart from the log.
"""
import asyncio
import json
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

import engine as engine_mod
import joblogs
from engine import HOME, Engine
from test_engine import FakeBrain, FakeSession
from test_job_guards import all_done, job_that, report

REAL = "You've hit your Fable limit · resets Dec 29 at 9am (Europe/Lisbon). Switch to another model to continue."
LISBON = ZoneInfo("Europe/Lisbon")


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_mod, "GUARD_CHECK", 0.01)
    e = Engine(tmp_path, FakeBrain())
    e.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    e.agents_dir.mkdir()
    e.requests_dir.mkdir()
    return e


def lisbon(*args) -> float:
    return datetime(*args, tzinfo=LISBON).timestamp()


def log_of(engine, rid) -> str:
    return engine.job_logs.read(rid)


def asks(engine) -> list[str]:
    return [a["prompt"] for a in engine.brain.asks]


# ---- reading limit messages

def test_the_real_limit_message_is_a_limit_and_gives_its_reset_time():
    now = lisbon(2026, 12, 27, 15, 0)
    assert joblogs.is_limit(REAL)
    assert joblogs.reset_time(REAL, now) == lisbon(2026, 12, 29, 9, 0)


def test_a_limit_message_without_a_time_is_still_a_limit():
    for text in ("You've hit your limit. Switch to another model to continue.", "Claude AI usage limit reached",
                 "API Error: 429 rate_limit_error"):
        assert joblogs.is_limit(text), text
        assert joblogs.reset_time(text, lisbon(2026, 12, 27, 15, 0)) is None, text


def test_other_reset_time_shapes():
    now = lisbon(2026, 12, 27, 15, 0)
    assert joblogs.reset_time("Your limit will reset at 3pm (Europe/Lisbon)", now) == lisbon(2026, 12, 28, 15, 0)
    assert joblogs.reset_time("limit · resets 5:30pm (Europe/Lisbon)", now) == lisbon(2026, 12, 27, 17, 30)
    assert joblogs.reset_time("You've hit your usage limit. Try again in 2 hours 5 minutes.", now) == now + 2 * 3600 + 300
    assert joblogs.reset_time("hit your limit · resets Jan 2 at 10am (Europe/Lisbon)", now) == lisbon(2027, 1, 2, 10, 0)
    assert joblogs.reset_time("resets Dec 29 at 9am (Not/AZone)", now) is not None  # an unknown zone: local time


def test_ordinary_failures_are_not_limits():
    for text in ("Claude ended without completing the turn (error_during_execution).", "connection reset by peer",
                 "File not found: limits.py"):
        assert not joblogs.is_limit(text), text


# ---- redaction, cap, pruning

def test_redaction_hides_keys_env_secrets_and_tokens_but_not_commits(monkeypatch):
    monkeypatch.setenv("STRIPE_KEY", "rk_live_abcdefghijklmnop")
    text = ("key hunter2secret, env rk_live_abcdefghijklmnop, sk-ant-api03-abcdefghijk, ghp_" + "a" * 30
            + ", Authorization: Bearer abc.def.ghijklmnop, PASSWORD=supersecret1, commit 3680232a" + "0" * 32)
    out = joblogs.redact(text, ["hunter2secret"])
    for secret in ("hunter2secret", "rk_live_abcdefghijklmnop", "sk-ant-api03", "ghp_aaa", "abc.def.ghijklmnop", "supersecret1"):
        assert secret not in out, secret
    assert "3680232a" + "0" * 32 in out and "PASSWORD=" in out


def test_a_log_stops_growing_at_its_cap_but_still_says_how_it_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(joblogs, "LOG_MAX", 2000)
    logs = joblogs.JobLogs(tmp_path)
    for i in range(200):
        logs.write("r1", "tool", f"step {i} " + "x" * 50)
    logs.write("r1", "end", "done")
    text = logs.path("r1").read_text()
    assert text.count("size cap") == 1 and "step 0 " in text and "step 199" not in text
    assert text.rstrip().endswith("done") and logs.path("r1").stat().st_size < 2500


def test_pruning_drops_old_logs_and_the_oldest_past_the_total_but_keeps_live_jobs(tmp_path, monkeypatch):
    logs = joblogs.JobLogs(tmp_path)
    now = time.time()
    for jid, age in (("old", 40), ("live", 40), ("mid", 5), ("new", 1)):
        logs.write(jid, "text", "y" * 1000)
        logs.save_state(jid, {}, force=True)
        for p in tmp_path.glob(f"{jid}.*"):
            os.utime(p, (now - age * 86400, now - age * 86400))
    assert logs.prune(keep=["live"], now=now) == 2  # old.log and old.state.json
    assert not logs.path("old").exists() and logs.path("live").exists() and logs.path("mid").exists()
    monkeypatch.setattr(joblogs, "TOTAL_MAX", sum(p.stat().st_size for p in tmp_path.iterdir() if p.name.split(".")[0] in ("live", "new")) + 10)
    logs.prune(keep=["live"], now=now)
    assert not logs.path("mid").exists() and logs.path("new").exists() and logs.path("live").exists()


# ---- a background job's log and state, as it works

async def test_the_log_and_state_are_written_while_the_job_runs_with_secrets_hidden(engine, monkeypatch):
    monkeypatch.setattr(joblogs, "STATE_EVERY", 0)
    engine.set_key(HOME, "MY_TOKEN", "tok-very-secret-value")
    gate = asyncio.Event()

    async def work(session, on_text):
        session._step("Write", {"file_path": "/tmp/out/report.md", "content": "hi"})
        await on_text("Working, with tok-very-secret-value in hand")
        await gate.wait()
        return "All done."
    job_that(monkeypatch, work)
    run = engine.start_run(HOME, "Research", "Look into it (brief)", source="ken")
    for _ in range(100):
        await asyncio.sleep(0.02)
        if "Working" in log_of(engine, run["id"]):
            break
    text = log_of(engine, run["id"])
    assert "Look into it (brief)" in text and "Working, with" in text and "input  Write" in text
    assert "tok-very-secret-value" not in text and "••••••" in text
    state = engine.job_logs.state(run["id"])
    assert state["status"] == "running" and state["files_changed"] == ["/tmp/out/report.md"]
    assert any("Working" in s for s in state["last_steps"]) and "tok-very" not in json.dumps(state)
    gate.set()
    await all_done(engine)
    text = log_of(engine, run["id"])
    assert "end    done" in text and "report All done." in text
    assert engine.job_logs.state(run["id"])["status"] == "done"


async def test_normal_jobs_are_unchanged_apart_from_the_log(engine, monkeypatch):
    async def work(session, on_text):
        await on_text("did it")
        return "did it"
    job_that(monkeypatch, work)
    run = engine.start_run(HOME, "Plain", "plain job", source="ken")
    await all_done(engine)
    row = engine._run_row(run["id"])
    assert (row["status"], row["summary"], row["pauses"], row["resume_at"]) == ("done", "did it", 0, None)
    assert "did it" in report(engine)  # Ken was told, as before
    brief = engine.brain.asks[0]
    assert brief["prompt"] == "plain job"  # the brief itself is untouched
    assert "Every ~15 minutes, commit your work" in brief["system"] and str(engine.job_logs.progress_path(run["id"])) in brief["system"]


async def test_a_scheduled_job_keeps_a_log_too(engine):
    await engine.run_job(HOME, "Morning brief please", job={"name": "morning-brief", "label": "Morning brief"})
    jid = engine.job_logs.latest("job-morning-brief-")
    assert jid and jid.startswith("job-morning-brief-")
    text = engine.job_logs.read(jid)
    assert "Morning brief please" in text and "did it" in text and "end    done" in text
    assert engine.job_logs.state(jid)["status"] == "done"


# ---- paused at a usage limit

def limited(monkeypatch, times: int | None = None, message: str = REAL):
    """The fake AI hits the usage limit (the first `times` asks, or always), then works."""
    count = {"n": 0}

    async def work(session, on_text):
        count["n"] += 1
        await on_text("Reading the code")
        if times is None or count["n"] <= times:
            raise RuntimeError(message)
        await on_text("finished the rest")
        return "finished the rest"
    return job_that(monkeypatch, work), count


async def test_a_job_that_hits_the_limit_is_paused_until_the_reset_not_failed(engine, monkeypatch):
    day = datetime.now(LISBON) + timedelta(days=2)  # a reset still ahead whenever this runs: REAL's date has passed
    words = REAL.replace("Dec 29", f"{day:%b} {day.day}")
    limited(monkeypatch, message=words)
    events = engine.subscribe()
    run = engine.start_run(HOME, "Build it", "the brief", source="ken")
    await all_done(engine)
    row = engine._run_row(run["id"])
    assert row["status"] == "paused" and row["pauses"] == 1
    assert row["resume_at"] == joblogs.reset_time(words) + engine_mod.PAUSE_AFTER_RESET
    assert row["resume_at"] > time.time() + 86400
    assert row["prompt"] == "the brief" and "paused (limit), resumes at" in row["activity"]
    assert not any("(Your background job" in p for p in asks(engine))  # no "didn't finish" report
    said = engine.messages(HOME)[-1]["text"]
    assert said.startswith("⏸") and "Build it" in said and "by itself at" in said
    seen = []
    while not events.empty():
        seen.append(events.get_nowait()["type"])
    assert "run.paused" in seen and "run.finished" not in seen
    assert "pause  " in log_of(engine, run["id"]) and engine.job_logs.state(run["id"])["status"] == "paused"
    assert "paused at a usage limit" in await engine.state(HOME)


async def test_a_limit_without_a_time_waits_for_usage_readings_or_an_hour(engine, monkeypatch):
    limited(monkeypatch, message="You've hit your limit.")
    run = engine.start_run(HOME, "One", "brief one", source="ken")
    await all_done(engine)
    assert abs(engine._run_row(run["id"])["resume_at"] - (time.time() + engine_mod.PAUSE_RETRY)) < 30
    engine.limit_reset_at = lambda backend: time.time() + 600
    run = engine.start_run(HOME, "Two", "brief two", source="ken")
    await all_done(engine)
    assert abs(engine._run_row(run["id"])["resume_at"] - (time.time() + 600 + engine_mod.PAUSE_AFTER_RESET)) < 30


async def test_a_paused_job_resumes_by_itself_after_the_reset_with_a_resume_header(engine, monkeypatch):
    limited(monkeypatch, times=1)
    monkeypatch.setattr(engine_mod, "PAUSE_CHECK", 0.02)
    run = engine.start_run(HOME, "Build it", "the brief", source="ken")
    await all_done(engine)
    engine.db.execute("UPDATE runs SET resume_at=? WHERE id=?", (time.time() - 1, run["id"]))  # the reset has passed
    watcher = asyncio.create_task(engine._watch_paused())
    try:
        for _ in range(200):
            await asyncio.sleep(0.02)
            if engine._run_row(run["id"])["status"] == "done":
                break
        await all_done(engine)
    finally:
        watcher.cancel()
    row = engine._run_row(run["id"])
    assert row["status"] == "done" and row["summary"] == "finished the rest"
    resumed = [p for p in asks(engine) if "This is a resume" in p]
    assert len(resumed) == 1 and resumed[0].endswith("the brief")
    assert str(engine.job_logs.path(run["id"])) in resumed[0] and str(engine.job_logs.state_path(run["id"])) in resumed[0]
    assert "Reading the code" in resumed[0]  # its last steps
    text = log_of(engine, run["id"])
    assert text.count("brief  the brief") == 1 and "Resuming" in text and "end    done" in text
    assert "finished the rest" in report(engine)


async def test_overdue_job_uses_isolated_browser_during_account_refresh(engine, monkeypatch):
    import bot

    sessions, _ = limited(monkeypatch, times=1)
    rid = engine.start_run(HOME, "Read", "check the browser")["id"]
    await all_done(engine)
    assert engine._run_row(rid)["status"] == "paused"
    engine.db.execute("UPDATE runs SET resume_at=0 WHERE id=?", (rid,))
    sessions.clear()

    async def delayed_refresh(self):
        await asyncio.Future()  # the shared HTTP route isn't ready yet

    monkeypatch.setattr(bot, "ENGINE", engine)
    monkeypatch.setattr(bot, "KEN_HOME", engine.home)
    monkeypatch.setattr(bot, "WORKSPACE", engine.home_cwd)
    monkeypatch.setattr(bot, "BORN_FLAG", engine.home / "born")
    monkeypatch.setattr(bot, "HISTORY_DIR", engine.home / "history")
    monkeypatch.setattr(bot, "build_system", lambda: "KEN SOUL")
    monkeypatch.setattr(bot, "load_sessions", lambda: {})
    monkeypatch.setattr(bot, "migrate_jobs", lambda: None)
    monkeypatch.setattr(bot, "refresh_default_jobs", lambda: None)
    monkeypatch.setattr(bot.CodexOnboarding, "refresh", delayed_refresh)
    monkeypatch.setattr(engine, "agent_tools", lambda pid: {"browser": {"name": "signed-in"}})
    monkeypatch.setenv("KEN_WEB", "1")
    monkeypatch.delenv("KEN_PLATFORM", raising=False)
    monkeypatch.delenv("KEN_JOB_BROWSER", raising=False)
    monkeypatch.setenv("KEN_NODE", "node")
    monkeypatch.setenv("KEN_BROWSER_MCP", __file__)
    startup = asyncio.create_task(bot.start_engine())
    try:
        for _ in range(200):
            await asyncio.sleep(0.02)
            if sessions or startup.done():
                break
        if startup.done():
            await startup
        assert sessions and not startup.done()
        tools = sessions[0].mcp_fn()
        assert "--isolated" in tools["browser"]["args"]
        assert tools["their_chrome"] == {"name": "signed-in"}
        assert engine_mod.JOB_BROWSER in sessions[0].system()
    finally:
        startup.cancel()
        await asyncio.gather(startup, return_exceptions=True)
        await engine.close()


async def test_paused_job_cannot_resume_in_another_browser_after_restart(engine, monkeypatch):
    limited(monkeypatch, times=1)
    rid = engine.start_run(HOME, "Read", "check the browser")["id"]
    await all_done(engine)
    assert engine._run_row(rid)["status"] == "paused"
    engine.browser_changed()
    restarted = Engine(engine.home, FakeBrain())
    restarted.configure_home(engine.home_cwd, lambda: "KEN SOUL", lambda: "KEN AT WORK")
    restarted.resume_run(rid, by="auto")
    await all_done(restarted)
    row = restarted._run_row(rid)
    assert row["status"] == "failed" and "browser changed" in row["summary"]
    assert restarted.job_logs.state(rid)["status"] == "failed"
    assert not asks(restarted)


async def test_browser_change_while_selecting_job_model_stops_before_first_call(engine):
    async def choices(backend):
        engine.browser_changed()
        return ["other"]

    engine.model_choices = choices
    rid = engine.start_run(HOME, "Read", "check the browser", model="other")["id"]
    await all_done(engine)
    assert "browser changed" in engine._run_row(rid)["summary"]
    assert not asks(engine)


async def test_resume_now_and_cancel(engine, monkeypatch):
    limited(monkeypatch, times=1)
    run = engine.start_run(HOME, "Now", "brief now", source="ken")
    await all_done(engine)
    engine.resume_run(run["id"])
    await all_done(engine)
    assert engine._run_row(run["id"])["status"] == "done"
    with pytest.raises(ValueError):
        engine.resume_run(run["id"])  # not paused any more

    limited(monkeypatch)
    run = engine.start_run(HOME, "Cancel me", "brief cancel", source="ken")
    await all_done(engine)
    assert engine._run_row(run["id"])["status"] == "paused"
    await engine.stop_run(run["id"], by="you")
    row = engine._run_row(run["id"])
    assert (row["status"], row["resume_at"]) == ("stopped", None) and "Cancelled" in row["summary"]
    assert engine.paused_runs() == []


async def test_a_resume_request_from_ken(engine, monkeypatch):
    limited(monkeypatch, times=1)
    run = engine.start_run(HOME, "Asked", "brief asked", source="ken")
    await all_done(engine)
    engine.handle_request({"type": "resume", "run": run["id"]})
    await all_done(engine)
    assert engine._run_row(run["id"])["status"] == "done"


async def test_the_third_pause_stops_the_job_and_tells_them(engine, monkeypatch):
    limited(monkeypatch)
    run = engine.start_run(HOME, "Stubborn", "brief stubborn", source="ken")
    await all_done(engine)
    for _ in range(2):
        assert engine._run_row(run["id"])["status"] == "paused"
        engine.resume_run(run["id"], by="auto")
        await all_done(engine)
    row = engine._run_row(run["id"])
    assert (row["status"], row["pauses"]) == ("failed", 3) and "3 times" in row["summary"]
    assert "usage limit 3 times" in report(engine)
    assert engine.paused_runs() == []


async def test_the_resume_hook_for_other_accounts_is_called(engine, monkeypatch):
    limited(monkeypatch, times=1)
    called = []

    def elsewhere(row):
        called.append(row["id"])
        engine.resume_run(row["id"], by="auto")
        return True
    engine.resume_elsewhere = elsewhere
    run = engine.start_run(HOME, "Hook", "brief hook", source="ken")
    await all_done(engine)
    assert called == [run["id"]] and engine._run_row(run["id"])["status"] == "done"


async def test_the_app_can_read_a_log_resume_and_cancel(engine, monkeypatch, aiohttp_client):
    from web import WebApp
    limited(monkeypatch, times=1)
    run = engine.start_run(HOME, "Web", "brief web", source="ken")
    await all_done(engine)
    app = WebApp(engine, engine.home)
    client = await aiohttp_client(app.build())
    await client.get(f"/login?token={app.token}", allow_redirects=False)
    r = await (await client.get(f"/api/runs/{run['id']}/log")).json()
    assert r["status"] == "paused" and "brief web" in r["log"] and r["state"]["status"] == "paused"
    assert (await client.post(f"/api/runs/{run['id']}/resume", json={})).status == 200
    await all_done(engine)
    assert engine._run_row(run["id"])["status"] == "done"
    assert (await client.post(f"/api/runs/{run['id']}/resume", json={})).status == 400
    assert (await client.get("/api/runs/nope/log")).status == 404
    await engine.run_job(HOME, "brief", job={"name": "nightly-review"})
    r = await (await client.get("/api/jobs/nightly-review/log")).json()
    assert r["id"].startswith("job-nightly-review-") and "finished the rest" in r["log"]


# ---- found in review

def test_only_an_answer_that_is_the_limit_message_counts_as_one():
    for text in (REAL, "You've hit your limit.", "Claude AI usage limit reached|1767000000",
                 "Claude usage limit reached. Your limit will reset at 3pm (Europe/Lisbon)."):
        assert joblogs.is_only_limit(text), text
    for text in ("Done. Fixed the usage limit banner in settings.", "Added retries for 429 and rate limit errors.",
                 "Finished: the page now says when you've hit your limit.", "", REAL + " x" * 300):
        assert not joblogs.is_only_limit(text), text


async def test_a_job_whose_report_mentions_limits_still_ends_done(engine, monkeypatch):
    said = "Done. Fixed the usage limit banner: it now says limit reached and when it resets."

    async def work(session, on_text):
        await on_text(said)
        return said
    job_that(monkeypatch, work)
    run = engine.start_run(HOME, "Banner", "fix the banner", source="ken")
    await all_done(engine)
    row = engine._run_row(run["id"])
    assert (row["status"], row["pauses"], row["resume_at"]) == ("done", 0, None) and not engine.paused_runs()


def test_redaction_hides_signed_tokens_and_private_keys_and_a_secret_at_the_cut(tmp_path):
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    pem = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\nAAAAB3NzaC1yc2E\n-----END OPENSSH PRIVATE KEY-----"
    out = joblogs.redact(f"token {jwt} key {pem} after")
    assert "eyJhbGci" not in out and "b3BlbnNz" not in out and "AAAAB3Nz" not in out and out.endswith(" after")
    record = joblogs.JobRecord(joblogs.JobLogs(tmp_path), "r1", lambda t: t.replace("hunter2secret", joblogs.HIDDEN))
    record.on_step("Bash", {"command": "x" * 3975 + " hunter2secret"})  # the value straddles the 4,000 cut
    assert "hunter2" not in record.logs.read("r1")


def test_a_scheduled_jobs_last_log_is_its_own_not_a_longer_named_jobs(tmp_path):
    logs = joblogs.JobLogs(tmp_path)
    logs.write(joblogs.standing_id("brief", 1_800_000_000), "text", "the brief")
    logs.write(joblogs.standing_id("brief-extra", 1_800_000_100), "text", "the other")
    assert logs.latest("job-brief-") == joblogs.standing_id("brief", 1_800_000_000)
    assert logs.latest("job-brief-extra-") == joblogs.standing_id("brief-extra", 1_800_000_100)
    assert logs.latest("job-none-") is None


async def test_a_paused_job_of_a_project_is_told_its_project_again_when_it_resumes(engine, monkeypatch):
    limited(monkeypatch, times=1)
    engine.home_cwd.mkdir(exist_ok=True)
    (engine.home_cwd / "shed").mkdir()
    (engine.home_cwd / "shed" / "README.md").write_text("# Shed\n")
    (engine.home_cwd / "SOUL.md").write_text("## Projects\n- Garden shed: shed\n")
    run = engine.start_run(HOME, "Build it", "the brief", source="ken", project="shed")
    await all_done(engine)
    assert engine._run_row(run["id"])["status"] == "paused" and 'project "Garden shed"' in engine.brain.asks[0]["system"]
    engine.run_projects.clear()  # as after a restart: only the row remembers
    engine.resume_run(run["id"])
    await all_done(engine)
    assert engine._run_row(run["id"])["status"] == "done"
    assert 'project "Garden shed"' in [a for a in engine.brain.asks if "This is a resume" in a["prompt"]][0]["system"]


# ---- they switch AI accounts: a limit belongs to the account that hit it

@pytest.fixture
def signed_in(monkeypatch):
    """Ken on one Claude sign-in and nothing else (no key, no Ken AI credits left behind by another test)."""
    for name in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "first-login")


async def test_a_job_that_hits_the_old_accounts_limit_after_a_switch_carries_on_with_no_pause(engine, monkeypatch, signed_in):

    async def work(session, on_text):
        await on_text("Reading the code")
        if os.environ["CLAUDE_CODE_OAUTH_TOKEN"] == "first-login":
            os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = "second-login"  # they switch accounts while it works
            raise RuntimeError(REAL)  # ...and it then hits the limit of the one it started on
        return "finished on the new account"
    job_that(monkeypatch, work)
    run = engine.start_run(HOME, "Build it", "the brief", source="ken")
    await all_done(engine)
    row = engine._run_row(run["id"])
    assert row["status"] == "done" and row["summary"] == "finished on the new account"
    assert not any(m["text"].startswith("⏸") for m in engine.messages(HOME))  # nothing said about a pause
    assert [p for p in asks(engine) if "This is a resume" in p][0].endswith("the brief")
    text = log_of(engine, run["id"])
    assert "they have switched since" in text and "Resuming on the AI account in use now" in text
    assert "first-login" not in text and "second-login" not in text


async def test_a_limit_on_the_account_still_in_use_pauses_as_before(engine, monkeypatch, signed_in):
    limited(monkeypatch, times=1)
    run = engine.start_run(HOME, "Build it", "the brief", source="ken")
    await all_done(engine)
    assert engine._run_row(run["id"])["status"] == "paused"
    assert engine.messages(HOME)[-1]["text"].startswith("⏸")


async def test_a_paused_job_starts_again_when_they_switch_accounts(engine, monkeypatch, signed_in):
    limited(monkeypatch, times=1)
    monkeypatch.setattr(engine_mod, "PAUSE_CHECK", 0.02)
    run = engine.start_run(HOME, "Build it", "the brief", source="ken")
    await all_done(engine)
    assert engine._run_row(run["id"])["resume_at"] > time.time() + 600  # the old account's reset is far off
    watcher = asyncio.create_task(engine._watch_paused())
    try:
        await asyncio.sleep(0.2)
        assert engine._run_row(run["id"])["status"] == "paused"  # same account: it waits
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "second-login")
        for _ in range(200):
            await asyncio.sleep(0.02)
            if engine._run_row(run["id"])["status"] == "done":
                break
        await all_done(engine)
    finally:
        watcher.cancel()
    assert engine._run_row(run["id"])["status"] == "done"
    assert "Resuming on the AI account in use now" in log_of(engine, run["id"])


def test_the_account_fingerprint_follows_the_login_and_never_shows_it(tmp_path, monkeypatch):
    import onboarding

    for name in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KEN_OWN_LOGIN_ONLY", "1")
    assert onboarding.account("claude") == ""  # signed out: nothing to compare
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "first-login")
    first = onboarding.account("claude")
    assert first.startswith("claude:") and "first-login" not in first and first == onboarding.account("claude")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "second-login")
    assert onboarding.account("claude") not in ("", first)
    # The Mac's own Claude Code login: the account's id, which stays the same when the sign-in is renewed.
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN")
    monkeypatch.delenv("KEN_OWN_LOGIN_ONLY")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    (tmp_path / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": "one"}}))
    mac = onboarding.account("claude")
    os.utime(tmp_path / ".claude.json", (1, 1))
    (tmp_path / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": "two"}}))
    assert mac and onboarding.account("claude") not in ("", mac)
    # ChatGPT: the account in Ken's own Codex folder, not its tokens (they are renewed often).
    monkeypatch.setenv("KEN_CODEX_HOME", str(tmp_path))
    assert onboarding.account("codex") == ""
    (tmp_path / "auth.json").write_text(json.dumps({"tokens": {"account_id": "a", "access_token": "t1"}}))
    codex = onboarding.account("codex")
    (tmp_path / "auth.json").write_text(json.dumps({"tokens": {"account_id": "a", "access_token": "t2"}}))
    assert codex.startswith("codex:") and onboarding.account("codex") == codex
    (tmp_path / "auth.json").write_text(json.dumps({"tokens": {"account_id": "b", "access_token": "t2"}}))
    assert onboarding.account("codex") != codex


def test_usage_readings_of_the_old_account_are_dropped_after_a_switch(tmp_path, monkeypatch, signed_in):
    from usage import Usage

    u = Usage(tmp_path)
    u.record({"status": "rejected", "resetsAt": time.time() + 3600, "rateLimitType": "five_hour"})
    assert u.resets("claude") and u.reset_at("claude")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "second-login")
    assert u.resets("claude") == "" and u.reset_at("claude") is None and u.limits()["claude"] == []
    u.record({"status": "allowed", "resetsAt": time.time() + 7200, "rateLimitType": "five_hour", "utilization": 0.1})
    assert u.resets("claude") == "" and len(u.limits()["claude"]) == 1
