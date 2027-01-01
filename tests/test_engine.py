"""Engine + app server tests with a fake brain (no model calls)."""

import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brains import Brain, Session  # noqa: E402
from engine import GREET_AFTER, HOME, Engine, friendly_error  # noqa: E402


class FakeSession(Session):
    def __init__(self, brain, cwd, system, resume, model_fn=None, mcp_fn=None, env_fn=None):
        self.brain, self.cwd, self.system, self.session_id = brain, cwd, system, resume
        self.model_fn = model_fn or (lambda: "")
        self.env_fn = env_fn or (lambda: {})
        self.mcp_fn = mcp_fn or (lambda: {})
        self.busy = False
        self.warmed = False

    async def warm(self):
        self.warmed = True

    async def ask(self, prompt, on_text, on_tool=None, on_delta=None):
        self.brain.asks.append({"prompt": prompt, "system": self.system(), "cwd": self.cwd})
        self.busy = True
        try:
            if on_tool:
                await on_tool("Read · CONTEXT.md")
            if on_delta:
                await on_delta("did")
            await on_text("did it")
            self.session_id = self.session_id or "sess-1"
            return "did it"
        finally:
            self.busy = False

    async def interrupt(self):
        pass

    async def close(self):
        pass


class FakeBrain(Brain):
    def __init__(self):
        self.asks = []

    def session(self, *, cwd, system, resume=None, model_fn=None, mcp_fn=None, env_fn=None):
        return FakeSession(self, cwd, system, resume, model_fn, mcp_fn, env_fn)


async def test_backends_keep_distinct_sessions_and_agent_models(engine):
    agent = engine.create_agent("Writer")
    pid = agent["id"]
    engine.update_agent(pid, model="claude-test")
    engine.kv_set(f"session:{pid}", "claude-session")
    engine.brain.name = "codex"
    assert engine._chat_session(pid).session_id is None
    assert engine.get_agent(pid)["model"] == ""
    engine.update_agent(pid, model="gpt-test")
    await engine.send_message(pid, "hello")
    assert engine.kv_get(f"session:codex:{pid}") == "sess-1"
    assert engine.kv_get(f"session:{pid}") == "claude-session"
    engine.brain.name = "claude"
    assert engine.get_agent(pid)["model"] == "claude-test"
    engine.brain.name = "codex"
    assert engine.get_agent(pid)["model"] == "gpt-test"
    await engine.reset_chat(pid, clear=True)
    assert engine.kv_get(f"session:{pid}") is None
    assert engine.kv_get(f"session:codex:{pid}") is None


async def test_switching_from_legacy_claude_carries_recent_context_but_not_cleared_messages(engine):
    engine.log_message(HOME, "you", "old archived message")
    await engine.reset_chat(HOME, clear=True)
    await asyncio.gather(*engine._bg)  # the old thread's save to memory
    engine.log_message(HOME, "you", "current context")
    engine.kv_set(f"session:{HOME}", "legacy-claude")
    engine.brain.name = "codex"
    await engine.send_message(HOME, "continue")
    prompt = engine.brain.asks[-1]["prompt"]
    assert "current context" in prompt and "old archived message" not in prompt


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path, FakeBrain())
    e.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    e.agents_dir.mkdir()
    e.requests_dir.mkdir()
    return e


async def settle(engine):
    for _ in range(50):
        await asyncio.sleep(0.02)
        if all(t.done() for t in engine.run_tasks.values()):
            return


def test_projects_are_folders(engine, tmp_path):
    a = engine.create_agent("My Reader", context="Read-it-later app.")
    b = engine.create_agent("My Reader")
    assert a["id"] == "my-reader" and b["id"] == "my-reader-2"
    assert "Read-it-later app." in (tmp_path / "agents/my-reader/CONTEXT.md").read_text()
    assert (tmp_path / "agents/my-reader/files").is_dir()
    assert [p["id"] for p in engine.list_agents()] == ["my-reader", "my-reader-2"]
    assert engine.create_agent("Home")["id"] == "home-agent"
    assert engine.get_autonomy("my-reader")["ask"]


def test_project_folder_must_exist(engine, tmp_path):
    with pytest.raises(ValueError):
        engine.create_agent("X", path=str(tmp_path / "nope"))
    repo = tmp_path / "repo"
    repo.mkdir()
    assert engine.create_agent("Repo", path=str(repo))["workdir"] == str(engine.agents_dir / "repo")


def test_bad_ids_and_paths_rejected(engine):
    for bad in ("../etc", "", "A", "a/b", HOME):
        with pytest.raises(KeyError):
            engine.get_agent(bad)
    engine.create_agent("P")
    p = engine.new_file_path("p", "../../evil.txt")
    assert p.parent == engine.files_dir("p") and p.name == "evil.txt"
    p.write_text("x")
    assert engine.new_file_path("p", "evil.txt").name == "evil-2.txt"
    with pytest.raises(KeyError):
        engine.file_path("p", "../project.json")
    assert engine.file_path("p", "evil.txt") == p


async def test_project_chat_is_ken_plus_context(engine, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    engine.create_agent("MyReader", path=str(repo), context="For heavy readers.")
    events = []
    q = engine.subscribe()
    await engine.send_message("myreader", "hi")
    while not q.empty():
        events.append(q.get_nowait()["type"])
    ask = engine.brain.asks[0]
    assert ask["cwd"] == str(engine.agents_dir / "myreader") and str(repo) in ask["system"]
    assert ask["system"].startswith("KEN AT WORK") and "For heavy readers." in ask["system"]
    assert ask["prompt"].startswith("[") and ask["prompt"].endswith("hi")
    assert [m["role"] for m in engine.messages("myreader")] == ["you", "ken"]
    assert {"chat.busy", "chat.tool", "chat.delta", "message"} <= set(events)
    assert engine.kv_get("session:myreader") == "sess-1"


async def test_home_chat_and_history_hook(engine):
    seen = []
    engine.history_hook = lambda role, text: seen.append((role, text))
    heard = []

    async def listener(t):
        heard.append(t)

    await engine.send_message(HOME, "plan my day", via="telegram", listener=listener)
    assert engine.brain.asks[0]["system"].startswith("KEN SOUL") and "Your tools and keys" in engine.brain.asks[0]["system"]
    assert heard == ["did it"]
    assert seen == [("you", "plan my day"), ("ken", "did it")]
    assert engine.messages(HOME)[0]["via"] == "telegram"


async def test_hidden_prompts_and_quiet(engine):
    await engine.send_message(HOME, "", prompt="(job fired)", log_user=False, quiet=True)
    assert engine.messages(HOME) == []
    assert engine.brain.asks[0]["prompt"].endswith("(job fired)")


async def test_job_runs_apart_from_the_chat_and_sends_only_its_answer(engine):
    heard = []

    async def listener(t):
        heard.append(t)

    tag = {"name": "morning-brief", "label": "Morning brief"}
    assert await engine.run_job(HOME, "(brief)", job=tag, listener=listener) == "did it"
    assert heard == ["did it"] and HOME not in engine.chats  # a fresh session, not the chat's
    assert engine.messages(HOME)[-1]["job"] == tag
    await engine.send_message(HOME, "thanks")
    assert "Morning brief: did it" in engine.brain.asks[-1]["prompt"]  # the chat hears it once
    await engine.send_message(HOME, "and?")
    assert "Morning brief" not in engine.brain.asks[-1]["prompt"]


async def test_open_speaks_first_only_after_a_while(engine):
    engine.create_agent("P")
    await engine.on_open("p")
    assert engine.chats["p"].warmed
    assert len(engine.brain.asks) == 1 and engine.messages("p")[-1]["role"] == "ken"
    await engine.on_open("p")
    assert len(engine.brain.asks) == 1  # just spoke; don't greet again
    engine.db.execute("UPDATE events SET ts = ?", (time.time() - GREET_AFTER - 5,))
    await engine.on_open("p")
    assert len(engine.brain.asks) == 2


async def test_dropped_files_are_the_instruction(engine):
    engine.create_agent("P")
    f = engine.new_file_path("p", "bank.csv")
    f.write_text("a,b")
    await engine.files_dropped("p", ["bank.csv"])
    you = engine.messages("p")[0]
    assert you["role"] == "you" and you["files"] == ["bank.csv"]
    prompt = engine.brain.asks[0]["prompt"]
    assert "bank.csv" in prompt


async def test_chat_list_and_reset(engine):
    engine.create_agent("P")
    await engine.send_message("p", "yo")
    chats = engine.chats_list()
    assert [c["id"] for c in chats] == [HOME, "p"]
    assert chats[1]["last"] == "did it"
    await engine.reset_chat("p")
    assert engine.kv_get("session:p") is None


async def test_chat_list_newest_message_first_under_ken(engine):
    """Like a chat app (owner, 2026-12-11): Ken is pinned; the agent that last got a message sits right under it."""
    for name in ("Alpha", "Beta", "Gamma"):
        engine.create_agent(name)
    order = lambda: [c["id"] for c in engine.chats_list()]
    assert order()[0] == HOME and set(order()[1:]) == {"alpha", "beta", "gamma"}
    stamp = lambda pid, ts: engine.db.execute("UPDATE events SET ts=? WHERE project=? AND type='message'", (ts, pid))
    await engine.send_message("alpha", "one")
    stamp("alpha", 2_000_000_000)
    assert order()[:2] == [HOME, "alpha"]
    await engine.send_message("gamma", "two")
    stamp("gamma", 2_000_000_100)
    assert order() == [HOME, "gamma", "alpha", "beta"]
    await engine.send_message(HOME, "hello")  # a message to Ken moves nothing: it's pinned anyway
    await engine.send_message("alpha", "three")
    stamp("alpha", 2_000_000_200)
    assert order() == [HOME, "alpha", "gamma", "beta"]


def test_chat_list_preview_is_plain():
    from engine import plain_text

    md = "## Today\n**Calendar:** nothing today.\n\n**Inbox**\n- one from `Sam` about [the deal](https://x.y)\n|a|b|\n|---|---|"
    assert plain_text(md) == "Today\nCalendar: nothing today.\nInbox\n• one from Sam about the deal\n|a|b|"
    assert plain_text("2 * 3 * 4 and *really* ~~no~~") == "2 * 3 * 4 and really no"


async def test_web_auth_and_chats(engine, tmp_path, aiohttp_client):
    from web import WebApp

    app = WebApp(engine, tmp_path, rev="abc")
    client = await aiohttp_client(app.build())
    assert (await client.get("/api/chats")).status == 401
    assert (await client.get("/login?token=wrong", allow_redirects=False)).status == 403
    assert (await client.get(f"/login?token={app.token}", allow_redirects=False)).status == 302
    r = await client.post("/api/chats", json={"name": "MyReader"})
    assert r.status == 200
    chats = await (await client.get("/api/chats")).json()
    assert [c["id"] for c in chats] == [HOME, "myreader"]
    assert (await client.get("/api/chats/nope")).status == 404
    assert (await client.get("/api/chats/myreader/files/..%2Fproject.json")).status == 404
    assert (await client.get("/app.js")).status == 200
    assert (await client.get("/..%2Fbot.py")).status == 404
    # An agent made from what it's for alone is "New agent" until it names itself; agents are on for everyone.
    r = await client.post("/api/chats", json={"name": "", "context": "Keep my admin on track"})
    assert (await r.json())["name"] == "New agent"
    assert (await client.post("/api/chats", json={"name": "", "context": ""})).status == 400
    assert (await (await client.get("/api/meta")).json())["agents"] is True


async def test_approve_starts_work_and_result_lands_in_chat(engine):
    engine.create_agent("MyReader")
    a = engine.create_approval("myreader", "post", "Offline post", "Offline mode is here", "post to X")
    await engine.resolve_approval(a["id"], "approve", "Offline mode is HERE")
    await settle(engine)
    assert engine.get_approval(a["id"])["status"] == "approved"
    run = engine.list_runs(project="myreader")[0]
    assert run["status"] == "done" and "Offline mode is HERE" in run["prompt"]
    last = engine.messages("myreader")[-1]
    assert last["role"] == "ken" and last["run_title"] == "Offline post"
    b = engine.create_approval("myreader", "spend", "Ads", "$50")
    await engine.resolve_approval(b["id"], "skip")
    assert engine.get_approval(b["id"])["status"] == "skipped"


async def test_agent_requests(engine):
    import json, os
    engine.create_agent("MyReader")
    (engine.requests_dir / "a.json").write_text(json.dumps({"type": "approval", "project": "MyReader", "kind": "email", "title": "Reply", "body": "Hi"}))
    (engine.requests_dir / "b.json").write_text(json.dumps({"type": "run", "project": "myreader", "title": "Spec", "prompt": "write it"}))
    (engine.requests_dir / "c.json").write_text("{nope")
    old = time.time() - 5
    for f in sorted(engine.requests_dir.glob("*.json")):
        os.utime(f, (old, old))
        engine._ingest(f)
    await settle(engine)
    assert engine.pending_approvals()[0]["kind"] == "email"
    assert engine.list_runs(project="myreader")[0]["title"] == "Spec"
    assert (engine.requests_dir / "rejected" / "c.json").exists()
    today = engine.today()
    assert today["approvals"] and today["done"] and today["agents"][0]["pending"] == 1


def test_project_model_rename_and_folder(engine, tmp_path):
    engine.create_agent("Reader")
    engine.update_agent("reader", model="claude-haiku-4-5", name="My Reader")
    p = engine.get_agent("reader")
    assert p["model"] == "claude-haiku-4-5" and p["name"] == "My Reader"
    session = engine._chat_session("reader")
    assert session.model_fn() == "claude-haiku-4-5"
    with pytest.raises(ValueError):
        engine.update_agent("reader", path=str(tmp_path / "nope"))
    with pytest.raises(ValueError):
        engine.update_agent("reader", name="  ")
    repo = tmp_path / "repo"
    repo.mkdir()
    p = engine.update_agent("reader", path=str(repo))
    assert p["workdir"] == str(engine.agents_dir / "reader")  # it still lives under Ken
    assert str(repo) in engine.system("reader") and engine._chat_session("reader").cwd == p["workdir"]


async def test_remove_project_keeps_its_folder(engine, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "keep.txt").write_text("mine")
    engine.create_agent("Repo", path=str(repo))
    await engine.remove_agent("repo")
    assert [p["id"] for p in engine.list_agents()] == []
    assert (repo / "keep.txt").read_text() == "mine"
    assert not (tmp_path / "agents/repo").exists() and not (tmp_path / "agents/.removed").exists()


async def test_ken_knows_where_a_message_came_from(engine):
    await engine.send_message(HOME, "hi", via="telegram")
    await engine.send_message(HOME, "hi again", via="app")
    await engine.send_message(HOME, "", prompt="(Scheduled job)")
    first, second, job = (a["prompt"].splitlines()[0] for a in engine.brain.asks)
    assert "on their phone (Telegram)" in first
    assert "in the Ken app" in second
    assert "phone" not in job and "app" not in job


def test_migrates_projects_to_agents(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    old = tmp_path / "projects" / "reader"
    (old / "files").mkdir(parents=True)
    (old / "project.json").write_text('{"name": "Reader", "path": ""}')
    (old / "CONTEXT.md").write_text("# Reader")
    enc = lambda p: re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(p))  # noqa: E731
    history = tmp_path / "claude/projects" / enc(old)
    history.mkdir(parents=True)
    (history / "sess-1.jsonl").write_text("{}")
    e = Engine(tmp_path, FakeBrain())
    e.migrate()
    e.migrate()  # safe to repeat
    assert e.get_agent("reader")["name"] == "Reader"
    assert (tmp_path / "agents/reader/agent.json").exists() and (tmp_path / "agents/reader/memory").is_dir()
    assert (tmp_path / "projects").is_symlink() and (tmp_path / "projects/reader/CONTEXT.md").exists()
    assert (tmp_path / "claude/projects" / enc(tmp_path / "agents/reader") / "sess-1.jsonl").exists()


def test_migration_never_overwrites(tmp_path):
    for where, name in (("projects/a", "Old A"), ("projects/b", "B"), ("agents/a", "New A")):
        (tmp_path / where).mkdir(parents=True)
        (tmp_path / where / "agent.json").write_text(json.dumps({"name": name}))
    e = Engine(tmp_path, FakeBrain())
    e.migrate()
    assert e.get_agent("a")["name"] == "New A" and e.get_agent("b")["name"] == "B"
    assert (tmp_path / "projects/a").is_dir()  # the clash stays where it was


def test_agent_sees_only_its_folder_and_ken_sees_every_agent(engine):
    engine.create_agent("Reader", context="Grow MyReader revenue.")
    engine.create_agent("Brand", context="Grow my X following.")
    (engine.agents_dir / "brand/jobs.json").write_text('[{"name": "daily-post", "time": "09:00"}]')
    (engine.home / "memory").mkdir(exist_ok=True)
    (engine.home / "memory" / "voice.md").write_text("How they write\n")
    mine = engine.system("reader")
    assert "Grow MyReader revenue." in mine and "KEN AT WORK" in mine
    assert "voice.md — How they write" in mine and "never write there" in mine  # Ken's memory: read, never written
    assert "Brand" not in mine and "X following" not in mine and "KEN SOUL" not in mine
    brief = engine.chief_brief()
    assert "Reader (reader): Grow MyReader revenue." in brief and "jobs: daily-post" in brief


async def test_each_agent_gets_its_own_tools(engine):
    engine.tools = lambda only, backend: {t: {} for t in sorted(only)}
    engine.create_agent("Reader")
    assert engine.tools_config("reader")["use"] == ["browser", "email", "calendar"]  # no tools.json: everything
    first = engine._chat_session("reader")
    stripe = {"type": "http", "url": "https://mcp.stripe.com"}
    (engine.agents_dir / "reader/tools.json").write_text(json.dumps({"use": ["email", "nope"], "mcp": {"stripe": stripe}}))
    assert engine.agent_tools("reader") == {"email": {}, "stripe": stripe}
    assert "stripe" in engine.system("reader")
    assert engine._chat_session("reader") is not first  # reopened with the new tools


async def test_ken_creates_an_agent_that_sets_itself_up(engine):
    (engine.requests_dir / "a.json").write_text(json.dumps({"type": "agent", "name": "Brand", "context": "Grow my X following."}))
    os.utime(engine.requests_dir / "a.json", (time.time() - 5,) * 2)  # finished writing
    engine._ingest(engine.requests_dir / "a.json")
    for _ in range(50):
        await asyncio.sleep(0.02)
        if engine.brain.asks:
            break
    assert engine.get_agent("brand")
    made = engine.messages(HOME)[-1]  # where they asked: a line that opens the new agent
    assert made["agent_made"] == "brand" and "Brand" in made["text"]
    ask = engine.brain.asks[0]
    assert "You were just created" in ask["prompt"] and "Grow my X following." in ask["system"]


async def test_ken_passes_work_to_an_agent_in_its_chat(engine):
    engine.create_agent("Brand", context="Grow my X following.")
    engine.log_message("brand", "ken", "**Done:** posted the thread.")
    brief = engine.chief_brief()
    assert 'last said: "Done: posted the thread."' in brief and '"type": "message"' in brief
    engine.handle_request({"type": "message", "agent": "Brand", "text": "Add TikTok too."})
    for _ in range(50):
        await asyncio.sleep(0.02)
        if engine.brain.asks:
            break
    passed = next(m for m in engine.messages("brand") if m.get("via") == "ken")
    assert passed["role"] == "you" and passed["text"] == "Add TikTok too."
    sent = next(m for m in engine.messages(HOME) if m.get("agent_made"))  # in Ken's chat: a line that opens the agent
    assert sent["agent_made"] == "brand" and sent["text"] == "Sent to Brand."
    assert "From Ken" in engine.brain.asks[0]["prompt"] and "Add TikTok too." in engine.brain.asks[0]["prompt"]
    with pytest.raises(ValueError):
        engine.handle_request({"type": "message", "agent": "nobody", "text": "hi"})


def test_ken_reads_an_agents_chat(engine):
    from engine import chat_transcript

    engine.create_agent("Personal brand")
    engine.log_message("personal-brand", "you", "Find me viral reels")
    engine.log_message("personal-brand", "you", "Add TikTok too.", via="ken")
    engine.log_message("personal-brand", "ken", "Found 3.")
    out = chat_transcript(engine.home, "Personal Brand")
    assert "Them: Find me viral reels" in out and "Ken (passing on): Add TikTok too." in out and "Personal brand: Found 3." in out
    assert "last 1 messages" in chat_transcript(engine.home, "personal-brand", 1)
    assert "No agent called" in chat_transcript(engine.home, "nobody")
    assert "--chat <id>" in engine.chief_brief(read_chat="ken --chat")


async def test_keys_reach_only_their_agent_and_never_the_screen(engine, tmp_path):
    engine.create_agent("Reader")
    engine.create_agent("Brand")
    first = engine._chat_session("reader")
    engine.set_key("reader", "stripe key", "rk_live_supersecret123")
    engine.set_key_file("reader", "firebase.json", b'{"private_key": "x"}')
    assert engine.list_keys("reader") == [{"name": "STRIPE_KEY", "kind": "value"}, {"name": "firebase.json", "kind": "file"}]
    store = tmp_path / "credentials/agents/reader"
    if os.name != "nt":  # Windows has no owner-only file modes; the user's own folder keeps them private there
        assert oct((store / "keys.json").stat().st_mode & 0o777) == "0o600" and oct(store.stat().st_mode & 0o777) == "0o700"
    session = engine._chat_session("reader")
    assert session is not first and session.env_fn() == {"STRIPE_KEY": "rk_live_supersecret123", "KEN_CHAT": "reader", "KEN_HOLD_AFTER": "25", "KEN_HELD_DIR": str(engine.held_dir)}
    assert engine._chat_session("brand").env_fn() == {"KEN_CHAT": "brand", "KEN_HOLD_AFTER": "25", "KEN_HELD_DIR": str(engine.held_dir)}
    prompt = engine.system("reader")
    assert "$STRIPE_KEY" in prompt and "firebase.json" in prompt and "supersecret" not in prompt
    assert "$STRIPE_KEY" not in engine.system("brand")
    assert engine.mask("reader", "key is rk_live_supersecret123.") == "key is ••••••."
    with pytest.raises(ValueError):
        engine.set_key("reader", "1BAD", "x")
    assert engine.remove_key("reader", "STRIPE_KEY") == [{"name": "firebase.json", "kind": "file"}]


async def test_ken_itself_gets_keys_tools_and_an_editable_about(engine):
    engine.tools = lambda only, backend: {t: {} for t in sorted(only)}
    engine.set_key(HOME, "OPENAI_KEY", "sk-proj-abcdef123456")
    s = engine._chat_session(HOME)
    assert s.env_fn() == {"OPENAI_KEY": "sk-proj-abcdef123456", "KEN_CHAT": "home", "KEN_HOLD_AFTER": "25", "KEN_HELD_DIR": str(engine.held_dir)} and set(s.mcp_fn()) == {"browser", "email", "calendar"}
    assert "$OPENAI_KEY" in engine.system(HOME) and "abcdef" not in engine.system(HOME)
    assert engine.mask(HOME, "sk-proj-abcdef123456") == "••••••"
    engine.set_tools_use(HOME, ["browser"])  # an old switch: Ken itself still uses everything connected
    assert set(engine._chat_session(HOME).mcp_fn()) == {"browser", "email", "calendar"}
    engine.set_about_context(HOME, "# You are Ken")
    engine.write_note(HOME, "people.md", "Who they work with")
    about = engine.about(HOME)
    assert about["context"].startswith("# You are Ken") and about["memory"] == [{"name": "people.md", "about": "Who they work with"}]
    with pytest.raises(KeyError):
        engine.write_note(HOME, "../escape.md", "x")


def test_share_an_agent_without_its_keys(engine):
    engine.create_agent("Brand", context="Grow my X following.")
    engine.set_key("brand", "X_TOKEN", "secret-token-123")
    (engine.agents_dir / "brand/tools.json").write_text(json.dumps({"use": ["browser"], "mcp": {"x": {"url": "u", "headers": {"Authorization": "secret-token-123"}}}}))
    engine.write_note("brand", "voice.md", "Short and dry.")
    data = engine.export_agent("brand")
    assert b"secret-token-123" not in data
    copy = engine.import_agent(data)
    assert copy["id"] == "brand-2" and "Grow my X following." in engine.get_context("brand-2")
    assert engine.read_note("brand-2", "voice.md").startswith("Short and dry.") and engine.list_keys("brand-2") == []



async def test_a_new_install_gets_kens_first_contact_once(engine):
    await engine.first_contact()
    assert engine.brain.asks == []  # not a new install: Ken waits for them
    engine.new_install = lambda: True
    await engine.first_contact()
    await engine.first_contact()  # it already spoke
    assert len(engine.brain.asks) == 1 and "very first contact" in engine.brain.asks[0]["prompt"]
    assert [m["role"] for m in engine.messages(HOME)] == ["ken"]


async def test_work_stops_only_after_the_brain_goes_quiet():
    import time as _time

    import engine as engine_mod

    class Session:
        last_activity = _time.monotonic()

    async def busy():  # keeps reporting progress, so it is never stopped
        for _ in range(6):
            Session.last_activity = _time.monotonic()
            await asyncio.sleep(0.05)
        return "done"
    assert await engine_mod.until_idle(Session, busy(), limit=0.1) == "done"

    async def silent():
        await asyncio.sleep(5)
    Session.last_activity = _time.monotonic()
    with pytest.raises(asyncio.TimeoutError):
        await engine_mod.until_idle(Session, silent(), limit=0.1)


def test_failed_replies_read_as_plain_words_not_json():
    codex = Exception('{"type":"error","status":400,"error":{"type":"invalid_request_error","message":"The \'gpt-6-astra\' model is not supported when using Codex with a ChatGPT account."}}')
    assert friendly_error(codex, "codex") == "ChatGPT can't use that model with your account. Pick another model at the top."
    assert friendly_error(Exception("401 Unauthorized"), "claude") == "Your Claude connection stopped working."
    assert friendly_error(Exception("disk full"), "claude") == "Something went wrong on Ken's side."


async def test_work_started_from_a_phone_message_quotes_it_when_done(engine):
    engine.create_agent("MyReader")
    q = engine.subscribe()
    engine.chat_origin = 42  # a turn answering phone message 42 asks for an OK
    a = engine.create_approval("myreader", "post", "Offline post", "Offline mode is here")
    engine.chat_origin = None
    await engine.resolve_approval(a["id"], "approve")
    await settle(engine)
    engine.start_run("myreader", "Later", "tidy up")  # nothing on the phone started this one
    await settle(engine)
    events = [q.get_nowait() for _ in range(q.qsize())]
    assert next(e for e in events if e["type"] == "approval.created")["origin"] == 42
    finished = [e for e in events if e["type"] == "run.finished"]
    assert [e["origin"] for e in finished] == [42, None]
    assert engine.origins == {}


async def test_a_turn_carries_its_phone_message_and_lets_go_after(engine):
    seen = []

    async def listener(text):
        seen.append(engine.chat_origin)

    await engine.send_message(HOME, "hi", via="telegram", listener=listener, origin=7)
    assert seen == [7] and engine.chat_origin is None


async def test_files_picked_in_the_mac_app_are_copied_by_path(engine, tmp_path, aiohttp_client):
    from web import WebApp
    app = WebApp(engine, tmp_path, rev="abc")
    client = await aiohttp_client(app.build())
    await client.get(f"/login?token={app.token}", allow_redirects=False)
    picked = tmp_path / "picked"
    picked.mkdir()
    (picked / "receipt.pdf").write_bytes(b"%PDF-1")
    r = await client.post("/api/chats/home/files/paths?attach=1", json={"paths": [str(picked / "receipt.pdf")]})
    assert r.status == 200 and (await r.json())["saved"] == ["receipt.pdf"]
    assert (engine.files_dir(HOME) / "receipt.pdf").read_bytes() == b"%PDF-1"
    assert (await client.post("/api/chats/home/files/paths", json={"paths": [str(picked)]})).status == 400  # a folder isn't a file
    assert (await client.post("/api/chats/home/files/paths", json={"paths": []})).status == 400


async def test_a_job_request_gets_its_run_id_written_back(engine):
    """Ken could only learn a job's id from the next message's list of running jobs: no way to stop the job it had
    just started, or to tell two with similar titles apart."""
    assert f"{engine.requests_dir}/started/" in engine.system(HOME)
    f = engine.requests_dir / "reel-job.json"
    f.write_text(json.dumps({"type": "run", "title": "🎬 Reel", "prompt": "edit /tmp/v.mp4 into a reel"}))
    stale = engine.requests_dir / "started" / "last-week.json"
    stale.parent.mkdir()
    stale.write_text("{}")
    for path, age in ((f, 5), (stale, 3 * 86400)):
        os.utime(path, (time.time() - age,) * 2)
    engine._ingest(f)
    receipt = json.loads((engine.requests_dir / "started" / "reel-job.json").read_text())
    run = engine.list_runs(project=HOME)[0]
    assert receipt == {"run": run["id"], "title": "🎬 Reel", "status": "queued"}
    assert not f.exists() and not stale.exists()  # old receipts are cleared
    assert list(engine.requests_dir.glob("*.json")) == []  # a receipt is never read as a request
    engine.handle_request({"type": "stop", "run": receipt["run"]})  # the id works straight away
    await settle(engine)
    assert engine._run_row(receipt["run"])["status"] == "stopped"
    # only jobs get one
    g = engine.requests_dir / "fb.json"
    g.write_text(json.dumps({"type": "stop", "run": receipt["run"]}))
    os.utime(g, (time.time() - 5,) * 2)
    engine._ingest(g)
    assert not (engine.requests_dir / "started" / "fb.json").exists()


async def test_ken_hands_long_work_to_a_background_job_that_reports_back(engine):
    assert "BACKGROUND JOBS" in engine.system(HOME)
    f = engine.requests_dir / "job.json"
    f.write_text(json.dumps({"type": "run", "title": "🎬 Reel", "prompt": "edit /tmp/v.mp4 into a reel"}))
    old = time.time() - 5
    os.utime(f, (old, old))
    engine._ingest(f)
    await settle(engine)
    for _ in range(50):  # the report wakes Ken in the background
        await asyncio.sleep(0.02)
        if all(t.done() for t in engine._bg):
            break
    run = engine.list_runs(project=HOME)[0]
    assert run["status"] == "done" and run["source"] == "ken"
    job, report = engine.brain.asks[0], engine.brain.asks[1]
    assert job["prompt"] == "edit /tmp/v.mp4 into a reel"  # only the brief, never the conversation
    assert job["cwd"] == str(engine.home_cwd) and "You are a background job" in job["system"]
    assert 'background job "🎬 Reel" finished' in report["prompt"] and "did it" in report["prompt"]
    last = engine.messages(HOME)[-1]
    assert last["role"] == "ken" and last["via"] == "background"
    assert not [m for m in engine.messages(HOME) if m["role"] == "you"]


async def test_background_jobs_start_while_the_computer_has_room_and_ken_can_stop_one(engine, monkeypatch):
    import engine as engine_module
    import usage
    monkeypatch.setattr(engine_module, "ROOM_CHECK", 0.01)
    monkeypatch.setattr(usage, "room_for_more", lambda running: running < 2)  # room for two, this time
    gate = asyncio.Event()
    ask = FakeSession.ask

    async def slow(self, prompt, on_text, on_tool=None, on_delta=None):
        if prompt.startswith("job"):
            await gate.wait()
        return await ask(self, prompt, on_text, on_tool, on_delta)

    FakeSession.ask = slow
    try:
        runs = [engine.start_run(HOME, f"Job {i}", f"job {i}", source="ken") for i in range(3)]
        await asyncio.sleep(0.05)
        assert [engine._run_row(r["id"])["status"] for r in runs] == ["running", "running", "queued"]
        assert f'{runs[0]["id"]} "Job 0"' in await engine.state(HOME)
        # Asked how a job is going, Ken sees what it's actually doing (its latest steps), not just its name.
        engine.emit("run.text", project=HOME, run=runs[0]["id"], text="Checked 40 of 84 profiles, going slowly")
        assert "latest steps: 0m ago: Checked 40 of 84 profiles, going slowly" in await engine.state(HOME)
        engine.handle_request({"type": "stop", "run": runs[2]["id"]})
        await asyncio.sleep(0.05)
        assert engine._run_row(runs[2]["id"])["status"] == "stopped"
        assert engine.messages(HOME)[-1]["text"] == '■ Ken stopped the background job "Job 2".'
        assert 'stopped, not finished: "Job 2"' in await engine.state(HOME)
        assert "stopped, not finished" not in await engine.state(HOME)  # said once
        # Stopped halfway: it says who stopped it and what it had made, so nothing is lost.
        (engine.home_cwd / "videos").mkdir(parents=True, exist_ok=True)
        (engine.home_cwd / "videos" / "cut.mp4").write_bytes(b"x")
        (engine.home_cwd / "videos" / "node_modules").mkdir()
        (engine.home_cwd / "videos" / "node_modules" / "dep.js").write_text("x")
        await engine.stop_run(runs[0]["id"], by="you")
        stopped = engine.messages(HOME)[-1]["text"]
        assert stopped.startswith('■ You stopped the background job "Job 0".')
        assert "`videos/cut.mp4`" in stopped and "dep.js" not in stopped
        gate.set()
        await settle(engine)
    finally:
        FakeSession.ask = ask
    assert [engine._run_row(r["id"])["status"] for r in runs] == ["stopped", "done", "stopped"]


def test_files_named_in_chat_open_but_never_keys_or_hidden_folders(engine, tmp_path_factory, monkeypatch):
    user = tmp_path_factory.mktemp("user")
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))  # Windows finds home here
    report = engine.home_cwd / "reports" / "lighthouses.md"
    report.parent.mkdir(parents=True)
    report.write_text("# Lighthouses")
    assert engine.shared_file("reports/lighthouses.md") == report.resolve()
    assert engine.shared_file("work/reports/lighthouses.md") == report.resolve()
    assert engine.shared_file(f"`{report}`") == report.resolve()
    doc = user / "Documents" / "plan.pdf"
    doc.parent.mkdir(parents=True)
    doc.write_text("pdf")
    assert engine.shared_file("~/Documents/plan.pdf") == doc.resolve()
    (user / ".ssh").mkdir()
    (user / ".ssh" / "id_rsa").write_text("secret")
    (engine.home / ".env").write_text("TOKEN=x")
    engine.keys_dir(HOME).mkdir(parents=True)
    (engine.keys_dir(HOME) / "keys.json").write_text("{}")
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as quick:  # a before/after Ken made in the temp folder
        quick.write(b"jpg")
    try:
        assert engine.shared_file(quick.name) == Path(quick.name).resolve()
    finally:
        os.unlink(quick.name)
    logo = engine.home / "files" / "logo.png"  # a folder Ken picked itself: the picture still shows in the chat
    logo.parent.mkdir()
    logo.write_bytes(b"png")
    assert engine.shared_file(str(logo)) == logo.resolve()
    (engine.home / "files" / "notes.json").write_text("{}")
    (engine.home / ".hidden").mkdir()
    (engine.home / ".hidden" / "pic.png").write_bytes(b"png")
    for bad in ("~/.ssh/id_rsa", str(engine.home / ".env"), str(engine.keys_dir(HOME) / "keys.json"),
                str(engine.home / "files" / "notes.json"), str(engine.home / ".hidden" / "pic.png"),
                "reports/../../.env", "/etc/hosts", "missing.md"):
        with pytest.raises(KeyError):
            engine.shared_file(bad)


def test_skills_ken_ships_with_update_unless_made_their_own_or_removed(engine, tmp_path):
    from engine import prepare_skills
    shipped = tmp_path / "shipped"
    (shipped / "video").mkdir(parents=True)
    (shipped / "video" / "SKILL.md").write_text("---\nname: video\ndescription: reels\n---\nv1")
    prepare_skills(engine.home, shipped)
    assert engine.read_skill("video")["text"] == "v1" and engine.read_skill("video")["parts"] == []
    (shipped / "video" / "SKILL.md").write_text("---\nname: video\n---\nv2")
    prepare_skills(engine.home, shipped)
    assert engine.read_skill("video")["text"] == "v2"  # updates with Ken
    (engine.home / "skills" / "video" / ".from-ken").unlink()
    (shipped / "video" / "SKILL.md").write_text("---\nname: video\n---\nv3")
    prepare_skills(engine.home, shipped)
    assert engine.read_skill("video")["text"] == "v2"  # made their own: left alone
    (engine.home / "skills" / "video" / ".from-ken").touch()
    engine.remove_skill("video")
    prepare_skills(engine.home, shipped)
    assert engine.list_skills() == []  # removed stays removed


def test_a_skill_ken_stopped_shipping_goes_unless_made_their_own(engine, tmp_path):
    from engine import prepare_skills
    shipped = tmp_path / "shipped"
    for name in ("video", "video-kit", "mine"):
        (shipped / name).mkdir(parents=True)
        (shipped / name / "SKILL.md").write_text(f"---\nname: {name}\n---\nx")
    prepare_skills(engine.home, shipped)
    (engine.home / "skills" / "mine" / ".from-ken").unlink()  # they made this one their own
    (engine.home / "skills" / "theirs").mkdir()  # and added one of their own
    (engine.home / "skills" / "theirs" / "SKILL.md").write_text("---\nname: theirs\n---\ny")
    import shutil
    shutil.rmtree(shipped / "video-kit")
    shutil.rmtree(shipped / "mine")
    prepare_skills(engine.home, shipped)
    assert sorted(p.name for p in (engine.home / "skills").iterdir() if not p.name.startswith(".")) == ["mine", "theirs", "video"]


async def test_a_new_message_while_ken_is_busy_is_answered_at_once(engine):
    class Busy(FakeSession):  # the chat, stuck on a long piece of work
        steered = []

        async def steer(self, prompt, taken=None):
            self.steered.append(prompt)
            self.taken = taken
            return True

        async def read_now(self):
            self.hurried = True
            return True

    busy = Busy(engine.brain, str(engine.home_cwd), lambda: "", None)
    busy.busy = True
    engine.chats[HOME] = busy
    lock = engine.chat_locks.setdefault(HOME, asyncio.Lock())
    await lock.acquire()
    live = engine.subscribe()
    working = []  # what the screens heard about Ken working

    def told():  # what the screens heard about messages waiting to be read
        out = []
        while not live.empty():
            ev = live.get_nowait()
            if ev["type"] == "chat.queued":
                out.append(ev["ids"])
            if ev["type"] == "chat.busy":
                working.append(ev["busy"])
        return out
    try:
        assert await engine.send_message(HOME, "what's 2+2?", steer=True)
        side = engine.brain.asks[-1]
        assert "You're busy in the main chat" in side["system"] and "what's 2+2?" in side["prompt"]
        assert engine.messages(HOME)[-1]["text"] == "did it" and not busy.steered  # answered, the work left alone
        # Ken was on it the whole time, so it never showed as waiting (Queued): the chat showed Ken working.
        assert told() == [] and not engine.chat_view(HOME)["queued"]
        assert working[0] is True
        assert not await engine.send_now(HOME)  # nothing waits: Send now has nothing to do

        async def about_the_work(prompt, on_text, on_tool=None, on_delta=None):
            await on_text("STEER")
        FakeSession.ask, real = about_the_work, FakeSession.ask
        try:
            assert await engine.send_message(HOME, "actually make it blue", steer=True)
        finally:
            FakeSession.ask = real
        assert busy.steered and "make it blue" in busy.steered[0]  # a change to the work joins the work
        # It waits in the work until Ken's next step: Queued on their screens, with Send now.
        blue = next(m["id"] for m in engine.messages(HOME) if m.get("text") == "actually make it blue")
        assert engine.chat_view(HOME)["queued"] == [blue] and told() == [[blue]]
        assert await engine.send_now(HOME) and busy.hurried  # Send now: Ken stops its step and reads it
        busy.taken()  # the AI has read it
        assert not engine.chat_view(HOME)["queued"] and told() == [[]]
    finally:
        engine.unsubscribe(live)
        lock.release()
    engine.chats.pop(HOME, None)
    await engine.send_message(HOME, "thanks")
    assert "you also answered these on the side" in engine.brain.asks[-1]["prompt"] and "2+2" in engine.brain.asks[-1]["prompt"]


async def test_a_side_answer_shows_ken_working_not_a_waiting_message(engine):
    # Owner, 2026-12-16: a message sent while Ken was sending an email said "Queued" for 21 seconds with no sign of
    # work. Ken was answering it on the side the whole time, and the work it was "waiting" for had already finished.
    # While a side answer is being written the chat shows Ken working, also once the other reply is over; the message
    # is never marked as waiting, so there is no Send now that does nothing.
    busy = FakeSession(engine.brain, str(engine.home_cwd), lambda: "", None)
    busy.busy = True
    engine.chats[HOME] = busy
    lock = engine.chat_locks.setdefault(HOME, asyncio.Lock())
    await lock.acquire()
    live = engine.subscribe()
    seen = {}

    async def slow_answer(self, prompt, on_text, on_tool=None, on_delta=None):
        seen["while writing"] = (engine.chat_view(HOME)["busy"], engine.chat_view(HOME)["queued"], engine.busy())
        # The reply Ken was busy with ends (as its turn does): the chat must still show Ken working.
        lock.release()
        engine._show_working(HOME, bool(engine._answering.get(HOME)))
        seen["other reply over"] = (engine.chat_view(HOME)["busy"], engine.chat_working(HOME), engine.busy())
        assert not await engine.send_now(HOME)  # nothing is waiting
        await on_text("About 500 euros.")
    FakeSession.ask, real = slow_answer, FakeSession.ask
    try:
        assert await engine.send_message(HOME, "what do the old ones cost?", steer=True)
    finally:
        FakeSession.ask = real
        engine.unsubscribe(live)
    assert seen == {"while writing": (True, [], True), "other reply over": (True, True, True)}
    events = []
    while not live.empty():
        events.append(live.get_nowait())
    assert [e["busy"] for e in events if e["type"] == "chat.busy"] == [True, True, False]  # off only when it's answered
    # With Ken's other reply now the last thing in the chat, the thread still says Ken is thinking.
    kinds = [e["type"] for e in events if e["type"] in ("chat.busy", "chat.tool")]
    assert kinds == ["chat.busy", "chat.busy", "chat.tool", "chat.busy"]
    assert next(e for e in events if e["type"] == "chat.tool")["text"] == "Thinking…"
    assert not [e for e in events if e["type"] == "chat.queued"]
    assert engine.messages(HOME)[-1]["text"] == "About 500 euros."
    assert not engine.chat_view(HOME)["busy"] and not engine._answering and not engine.busy()


async def test_stop_ends_a_side_answer_and_leaves_a_background_job_alone(engine):
    # Stop shows while a side answer is being written. It ends that answer at once (even one that hasn't started
    # talking), nothing else picks the message up, and a reply that became a background job carries on.
    class Job(FakeSession):
        interrupted = False

        async def interrupt(self):
            self.interrupted = True

    job = Job(engine.brain, str(engine.home_cwd), lambda: "", None)
    job.busy = True
    engine.chats[HOME] = job
    engine.handed[HOME] = "run-1"
    lock = engine.chat_locks.setdefault(HOME, asyncio.Lock())
    await lock.acquire()
    started = asyncio.Event()

    async def never_answers(self, prompt, on_text, on_tool=None, on_delta=None):
        started.set()
        await asyncio.sleep(60)
    FakeSession.ask, real = never_answers, FakeSession.ask
    try:
        sending = asyncio.ensure_future(engine.send_message(HOME, "and the weather?", steer=True))
        await asyncio.wait_for(started.wait(), 2)
        assert engine.chat_view(HOME)["busy"]
        assert await engine.stop_chat(HOME)
        assert await asyncio.wait_for(sending, 2)
    finally:
        FakeSession.ask = real
        engine.handed.pop(HOME, None)
        lock.release()
    assert not job.interrupted  # the background job wasn't touched
    assert not engine.chat_view(HOME)["busy"] and not engine.queued and not engine._answering
    assert engine.messages(HOME)[-1]["text"] == "and the weather?"  # no answer, and no second try behind their back



def test_room_for_one_more_job_is_read_from_the_computer(monkeypatch):
    import usage
    monkeypatch.setattr(usage.sys, "platform", "linux")
    monkeypatch.setattr(usage.os, "getloadavg", lambda: (0.5, 0, 0), raising=False)  # Windows has none
    monkeypatch.setattr(usage.os, "cpu_count", lambda: 8)
    gb = 2**30
    monkeypatch.setattr(usage, "ken_memory", lambda root=None: 3 * gb)  # the chat and two jobs: 1 GB each
    monkeypatch.setattr(usage, "memory", lambda: {"total": 8 * gb, "available": 5 * gb})
    assert usage.room_for_more(2)
    monkeypatch.setattr(usage, "memory", lambda: {"total": 8 * gb, "available": 1.5 * gb})
    assert not usage.room_for_more(2)  # another 1 GB job would leave too little
    monkeypatch.setattr(usage, "memory", lambda: {"total": 8 * gb, "available": 5 * gb})
    monkeypatch.setattr(usage.os, "getloadavg", lambda: (9.0, 0, 0))
    assert usage.room_for_more(2)  # every processor busy, but jobs mostly wait on the AI: memory decides
    monkeypatch.setattr(usage.os, "getloadavg", lambda: (64.0, 0, 0))
    assert not usage.room_for_more(2)  # swamped


async def test_clearing_a_chat_files_what_mattered_into_memory(engine):
    engine.log_message(HOME, "you", "I moved to Porto last week")
    engine.log_message(HOME, "ken", "Nice, noted.")
    assert await engine.reset_chat(HOME, clear=True)
    await asyncio.gather(*engine._bg)
    ask = engine.brain.asks[-1]
    assert "cleared this chat" in ask["prompt"] and "Porto" in ask["prompt"] and str(engine.memory_dir(HOME)) in ask["prompt"]
    assert engine.chat_view(HOME)["messages"] == []
    engine.log_message(HOME, "ken", "Morning!")
    asks = len(engine.brain.asks)
    assert not await engine.reset_chat(HOME, clear=True)  # nothing they said: nothing to save
    assert len(engine.brain.asks) == asks


async def test_the_off_switch_stops_everything_and_keeps_it_off(engine, monkeypatch):
    import engine as engine_module
    killed = []
    monkeypatch.setattr(engine_module, "kill_children", lambda: killed.append(True))
    run = engine.start_run(HOME, "Tidy the inbox", "delete old emails")
    await engine.switch(False)
    assert killed and engine.is_off()
    assert engine._run_row(run["id"])["status"] == "stopped"
    asks = len(engine.brain.asks)
    assert not await engine.send_message(HOME, "hello")  # no replies
    assert await engine.run_job(HOME, "morning brief") == ""  # no briefs or jobs
    with pytest.raises(ValueError):
        engine.start_run(HOME, "Again", "x")  # no background work
    assert len(engine.brain.asks) == asks
    await engine.switch(True)
    assert not engine.is_off() and await engine.send_message(HOME, "hello")


async def test_a_session_that_never_answers_starts_over_fresh_with_the_last_messages(engine, monkeypatch):
    import engine as engine_module
    engine.log_message(HOME, "you", "plan my Lisbon trip")
    engine.log_message(HOME, "ken", "Booked the hotel.")
    engine.kv_set(f"session:{HOME}", "huge-old-session")
    calls = []
    real = FakeSession.ask

    async def hangs_once(self, prompt, on_text, on_tool=None, on_delta=None):
        calls.append(self.session_id)
        if len(calls) == 1:
            raise engine_module.NoAnswer
        return await real(self, prompt, on_text, on_tool, on_delta)
    monkeypatch.setattr(FakeSession, "ask", hangs_once)
    assert await engine.send_message(HOME, "and the flights?")
    assert calls[:2] == ["huge-old-session", None]  # the second try didn't resume the session that hung
    prompt = next(a["prompt"] for a in engine.brain.asks if "and the flights?" in a["prompt"])
    assert "fresh session" in prompt and "Booked the hotel." in prompt and prompt.count("and the flights?") == 1
    assert engine.messages(HOME)[-1]["text"] == "did it"


@pytest.mark.parametrize("tokens, window, rolls", [
    (40_000, 200_000, False),   # a normal thread keeps its session
    (60_000, 200_000, True),    # past 50K, fresh, though the model could take far more
    (60_000, 1_000_000, True),  # a huge window doesn't raise it
    (40_000, 64_000, True),     # a small model: half its window, if that's less
])
async def test_a_conversation_starts_fresh_past_50k_tokens_to_keep_messages_cheap(engine, monkeypatch, tokens, window, rolls):
    real = FakeSession.ask

    async def sized(self, prompt, on_text, on_tool=None, on_delta=None):
        self.context_tokens, self.context_window = tokens, window
        return await real(self, prompt, on_text, on_tool, on_delta)
    monkeypatch.setattr(FakeSession, "ask", sized)
    await engine.send_message(HOME, "hello")
    await asyncio.gather(*engine._bg)
    assert (engine.kv_get(f"session:{HOME}") is None) is rolls


async def test_a_heavy_conversation_rolls_over_into_memory_and_a_fresh_session(engine, monkeypatch):
    real = FakeSession.ask

    async def heavy(self, prompt, on_text, on_tool=None, on_delta=None):
        self.context_tokens, self.context_window = 150_000, 200_000
        return await real(self, prompt, on_text, on_tool, on_delta)
    monkeypatch.setattr(FakeSession, "ask", heavy)
    await engine.send_message(HOME, "remember I moved to Porto")
    await asyncio.gather(*engine._bg)
    assert engine.kv_get(f"session:{HOME}") is None  # the next message starts fresh
    assert any("Porto" in a["prompt"] and str(engine.memory_dir(HOME)) in a["prompt"] for a in engine.brain.asks)  # saved
    monkeypatch.setattr(FakeSession, "ask", real)
    await engine.send_message(HOME, "what's next?")
    assert "fresh session" in engine.brain.asks[-1]["prompt"] and "Porto" in engine.brain.asks[-1]["prompt"]
    await engine.send_message(HOME, "ok")
    assert "fresh session" not in engine.brain.asks[-1]["prompt"]  # once


async def test_a_voice_note_is_its_words_not_a_file_to_open(engine):
    """The words of a voice note are already written out; Ken shouldn't go open the recording."""
    await engine.send_message(HOME, "Which trip is cheaper?", files=["voice-17943.m4a", "IMG_1.heic"])
    prompt = engine.brain.asks[-1]["prompt"]
    assert "voice note" in prompt and "Attached in" in prompt
    attached = prompt.split("(Attached in", 1)[1].split(")", 1)[0]
    assert "IMG_1.heic" in attached and "voice-17943.m4a" not in attached


def test_steps_say_what_the_tool_is_working_on():
    from brains import describe_tool
    say = lambda cmd: describe_tool("Bash", {"command": cmd})
    assert say("ffmpeg -i IMG_5672.heic /tmp/a.jpg") == "Looking at your picture"
    assert say("ffprobe voice-1.m4a") == "Listening to the recording"
    assert say("ffmpeg -i clip.MOV -ss 3 cut.mp4") == "Editing your video"
    assert say("python3 ken.py --video-cut plan.json") == "Editing your video"


def test_steps_show_the_ai_s_own_words_and_name_the_app():
    from brains import describe_tool
    # A page written with `cat >` isn't "Looking through files": the AI said what the step is for.
    assert describe_tool("Bash", {"command": "cat > ornament.html <<'EOF'", "description": "Draw the ornament steps"}) == "Draw the ornament steps"
    assert describe_tool("Shell", {"command": "ken --canvas show a.html Steps"}) == "Drawing it for you"
    # Ken's own tools say what they do, not "one of your apps".
    assert describe_tool("mcp__media__transcribe_media", {"path": "/x/IMG_1.mov"}) == "Transcribing"
    assert describe_tool("mcp__exa__web_search_exa", {"query": "category:people Acme recruiter"}) == "Searching the web for Acme recruiter"
    assert describe_tool("mcp__exa__web_fetch_exa", {"urls": ["https://a.b"]}) == "Reading a web page"
    # Their apps by name, also through the apps' helper.
    assert describe_tool("mcp__apps__GMAIL_SEND_EMAIL", {}) == "Using Gmail"
    assert describe_tool("mcp__apps__COMPOSIO_MULTI_EXECUTE_TOOL", {"tools": [{"tool_slug": "NOTION_CREATE_PAGE"}]}) == "Using Notion"
    assert describe_tool("mcp__apps__COMPOSIO_SEARCH_TOOLS", {"queries": []}) == "Using your apps"
    # A page Ken writes to show them is a drawing.
    assert describe_tool("Write", {"file_path": "/w/ornament/ornament2.html", "content": "<p>"}) == "Drawing it for you"
    assert describe_tool("Write", {"file_path": "/w/notes.md"}) == "Writing notes.md"


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in converter is a shell script")
async def test_an_iphone_photo_reaches_ken_as_a_jpg(engine, tmp_path, monkeypatch):
    """The AI can't read HEIC: Ken gets a JPG of it, so it doesn't spend a step converting."""
    import engine as engine_mod
    tool = tmp_path / "convert"
    tool.write_text('#!/bin/sh\nfor a; do last="$a"; done\necho jpg > "$last"\n')
    tool.chmod(0o755)
    monkeypatch.setattr(engine_mod.shutil, "which", lambda name: str(tool) if name == "convert" else None)
    engine.files_dir(HOME).mkdir(parents=True, exist_ok=True)
    (engine.files_dir(HOME) / "IMG_5672.heic").write_bytes(b"heic")
    await engine.send_message(HOME, "How's this", files=["IMG_5672.heic"])
    assert "IMG_5672.jpg" in engine.brain.asks[-1]["prompt"]
    assert (engine.files_dir(HOME) / "IMG_5672.jpg").read_text().strip() == "jpg"


async def test_library_photos_they_attach_and_ken_shows(engine):
    a, b = "a" * 16, "b" * 16
    # Theirs, attached to a message: Ken hears what they are and their ids (never the links).
    await engine.send_message(HOME, "Make a reel from these", library=[{"id": a, "kind": "video", "place": "Porto", "url": "https://x"}, {"id": "nope"}])
    for _ in range(50):
        await asyncio.sleep(0.02)
        if engine.brain.asks:
            break
    prompt = engine.brain.asks[0]["prompt"]
    assert "from their Library" in prompt and f"id {a}" in prompt and "Porto" in prompt and "https://x" not in prompt
    # Ken showing the ones it picked: they land in the chat it's in, as pictures.
    engine.create_agent("Brand", context="Posts.")
    engine.handle_request({"type": "library_show", "agent": "brand", "items": [{"id": b, "kind": "photo", "name": "IMG_1.HEIC"}, {"id": "../x"}]})
    shown = engine.messages("brand")[-1]
    assert shown["role"] == "ken" and shown["library"] == [{"id": b, "kind": "photo", "name": "IMG_1.HEIC", "place": ""}]
    assert engine._session_env("brand")["KEN_CHAT"] == "brand"


def test_agent_pictures_its_own_emoji_else_a_guess_else_none(engine):
    insta = engine.create_agent("Instagram helper")
    plain = engine.create_agent("Zorbo")
    pics = {c["id"]: c["emoji"] for c in engine.chats_list()}
    assert pics["home"] == "" and pics[insta["id"]] == "📸" and pics[plain["id"]] == ""
    engine.update_agent(plain["id"], emoji="🦄")
    assert {c["id"]: c["emoji"] for c in engine.chats_list()}[plain["id"]] == "🦄"
    for bad in ("ab", "🦄 and more text", "1", " "):
        with pytest.raises(ValueError):
            engine.update_agent(plain["id"], emoji=bad)
    # What the agent wrote into agent.json itself: a real emoji is used, junk falls back to the guess.
    d = engine.agents_dir / insta["id"] / "agent.json"
    meta = json.loads(d.read_text()); meta["emoji"] = "not one"; d.write_text(json.dumps(meta))
    assert {c["id"]: c["emoji"] for c in engine.chats_list()}[insta["id"]] == "📸"
    assert engine.update_agent(insta["id"], emoji="🇵🇹")["emoji"] == "🇵🇹"


async def test_every_chat_hears_whats_new_in_their_library_since_it_last_spoke(engine):
    agent = engine.create_agent("Personal brand")
    asked = []
    engine.library_since = lambda since: (asked.append(since), "new in their Library since this chat last spoke: 3 videos")[1]
    engine.log_message(agent["id"], "ken", "Send me the clips?")
    before = engine._last_message_ts(agent["id"])
    engine.log_message(agent["id"], "you", "Can you see them now?")  # theirs is logged just before the turn
    assert "3 videos" in await engine.state(agent["id"])
    assert asked[-1] == before  # counted from Ken's last word, not from the message being answered
    assert "3 videos" in await engine.state("home")  # Ken too: the Library is theirs, not one chat's
    engine.library_since = lambda since: ""
    assert "Library" not in await engine.state(agent["id"])
    def broken(since):
        raise RuntimeError("site down")
    engine.library_since = broken
    assert await engine.state(agent["id"])  # a slow or broken Library never stops a reply


def test_a_chats_long_commands_carry_on_and_a_jobs_run_as_long_as_they_take(engine):
    from engine import HOME
    chat, job = engine._session_env(HOME), engine._session_env(HOME, job=True)
    assert chat["KEN_HOLD_AFTER"] == "25" and chat["KEN_HELD_DIR"] == str(engine.held_dir) and chat["KEN_CHAT"] == HOME
    assert "KEN_HOLD_AFTER" not in job and job["KEN_CHAT"] == HOME

async def test_an_upload_appears_in_the_chat_only_once_it_has_all_arrived(engine, tmp_path, aiohttp_client):
    # Ken, already working in a chat, looked at a clip that was still arriving and saw 7 MB of it (owner, 2026-12-03):
    # a small upload comes in under a hidden name and takes its real one in one step at the end.
    import aiohttp
    from web import WebApp
    app = WebApp(engine, tmp_path, rev="abc")
    client = await aiohttp_client(app.build())
    await client.get(f"/login?token={app.token}", allow_redirects=False)
    files = engine.files_dir(HOME)
    seen_mid_way = []

    async def body():
        yield b"a" * 200_000
        await asyncio.sleep(0.2)
        seen_mid_way.append(sorted(p.name for p in files.iterdir() if p.is_file()) if files.exists() else [])
        yield b"b" * 200_000

    form = aiohttp.FormData()
    form.add_field("file", body(), filename="clip.mp4", content_type="video/mp4")
    r = await client.post("/api/chats/home/files?attach=1", data=form)
    assert r.status == 200 and (await r.json())["saved"] == ["clip.mp4"]
    assert seen_mid_way == [[]]  # nothing under a real name while it was arriving
    assert (files / "clip.mp4").read_bytes() == b"a" * 200_000 + b"b" * 200_000
    assert not list(files.rglob("*.arriving"))  # nothing left behind
    import os, stat
    assert not (files / "clip.mp4").stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)  # read-only
    if os.name != "nt" and os.geteuid() != 0:
        with pytest.raises(PermissionError):
            open(files / "clip.mp4", "wb")  # nothing can write over what they sent



async def test_the_top_bar_warns_when_their_own_plan_is_near_a_limit(engine):
    # 2026-12-16: the owner wanted the chat's top bar to say when something's wrong with the AI it runs on, not to
    # always show "connected". Ken's word: their own Claude near or at a limit, read from replies.
    def drain(q):
        out = []
        while not q.empty():
            out.append(q.get_nowait())
        return out
    engine.brain.name = "claude"
    limits = {"claude": [{"label": "5 hour", "pct": 40, "near": False}, {"label": "Weekly", "pct": 93, "near": True}]}
    engine.plan_limits = lambda: limits
    events = engine.subscribe()

    # On Ken AI credits their own plan's limits don't matter to this chat: no warning from Ken (the site's usage says
    # when credits run low).
    engine.credits_model = lambda backend: "claude-haiku"
    assert "warn" not in await engine.runtime(HOME)
    engine.credits_model = None

    assert (await engine.runtime(HOME))["warn"] == "Your Claude is near its weekly limit."
    limits["claude"][1].update(pct=100)
    assert engine.ai_warning(HOME) == "Your Claude hit its weekly limit."

    # A reply that brings a new reading tells the screens to look again (chat.runtime), once.
    limits["claude"][1].update(pct=50, near=False)
    drain(events)
    await engine.send_message(HOME, "hi")
    assert len([e for e in drain(events) if e["type"] == "chat.runtime"]) == 1
    assert "warn" not in await engine.runtime(HOME)
    await engine.send_message(HOME, "again")
    assert not [e for e in drain(events) if e["type"] == "chat.runtime"]


def test_on_kens_site_the_ai_lives_in_the_plan_tab(monkeypatch):
    # Settings on Ken's site has one "Plan & AI" tab (2026-12-16); the Mac keeps its AI tab.
    from engine import settings_ai
    monkeypatch.delenv("KEN_PLATFORM", raising=False)
    assert settings_ai() == "Settings → AI"
    monkeypatch.setenv("KEN_PLATFORM", "agent37")
    assert settings_ai() == "Settings → Plan & AI"
    assert settings_ai("telegram") == "Settings → Plan & AI on kencomputer.dev"


def test_ken_s_working_notes_on_a_video_never_show_as_files_in_the_chat(engine):
    """Editing a video, Ken saves its words' timing and subtitles next to it: they showed in the chat as two loose
    files (owner, 2026-12-18). A subtitle file on its own is something made for them, and still shows."""
    agent = engine.create_agent("Brand")
    d = engine.files_dir(agent["id"])
    d.mkdir(parents=True, exist_ok=True)
    for name in ("IMG_6803.MOV", "IMG_6803.srt", "IMG_6803.words.json", "talk.srt", "notes.json"):
        (d / name).write_text("x")
    assert sorted(f["name"] for f in engine.list_files(agent["id"])) == ["IMG_6803.MOV", "notes.json", "talk.srt"]
    assert (d / "IMG_6803.words.json").exists() and (d / "IMG_6803.srt").exists()


@pytest.mark.parametrize("kind", ["no_answer", "credits", "job", "background"])
async def test_browser_change_blocks_automatic_retry(engine, monkeypatch, kind):
    from engine import NoAnswer, _BrowserChanged

    attempts = []

    async def interrupted(self, *args, **kwargs):
        attempts.append(self)
        engine.browser_changed()
        with pytest.raises(_BrowserChanged):
            self.mcp_fn()
        if kind == "no_answer":
            raise NoAnswer()
        raise RuntimeError("plan limit")

    monkeypatch.setattr(FakeSession, "ask", interrupted)
    monkeypatch.setattr(engine, "switch_to_credits", lambda pid: "" if kind == "no_answer" else "Switched.")
    if kind == "background":
        pid = engine.create_agent("Reader")["id"]
        rid = engine.start_run(pid, "Read", "check the browser")["id"]
        await engine.run_tasks[rid]
        assert "browser changed" in engine._run_row(rid)["summary"]
    elif kind == "job":
        assert "browser changed" in await engine.run_job(HOME, "check the browser")
    else:
        assert not await engine.send_message(HOME, "check the browser")
        assert "browser changed" in engine.messages(HOME)[-1]["text"]
    assert len(attempts) == 1
    assert engine._chat_session(HOME).mcp_fn() == {}


@pytest.mark.parametrize("switch_during", ["aside", "steer"])
async def test_busy_message_cannot_fall_back_to_another_browser(engine, monkeypatch, switch_during):
    busy = engine._chat_session(HOME)
    busy.busy = True
    lock = engine.chat_locks.setdefault(HOME, asyncio.Lock())
    await lock.acquire()
    attempts = []

    async def aside(self, *args, **kwargs):
        attempts.append("ask")
        if switch_during == "aside":
            engine.browser_changed()
            self.mcp_fn()  # a failed reconnect is caught by _reply_aside
        return ""

    async def steer(*args):
        attempts.append("steer")
        if switch_during == "steer":
            engine.browser_changed()
        busy.busy = False
        lock.release()
        return False

    monkeypatch.setattr(FakeSession, "ask", aside)
    monkeypatch.setattr(busy, "steer", steer)
    try:
        assert not await engine.send_message(HOME, "read the page", steer=True)
        assert attempts == (["ask"] if switch_during == "aside" else ["ask", "steer"])
        assert "browser changed" in engine.messages(HOME)[-1]["text"]
        assert engine.chats[HOME] is busy
    finally:
        if lock.locked():
            lock.release()


def test_browser_change_prevents_replaying_interrupted_turn_after_restart(engine):
    pid = engine.create_agent("Offline")["id"]
    engine._tools_file(pid).write_text('{"use":[]}')
    for chat in (HOME, pid):
        engine._turn_started(chat, "work in progress", None, None)
    engine.browser_changed()
    assert set(engine._turns()) == {pid}
