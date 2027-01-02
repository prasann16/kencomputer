"""A brand-new Ken in the cloud asks first how it should think: their Claude, their ChatGPT, or Ken AI credits.
Asked once (setup.json "ai"), never on the Mac, and nothing runs on the credits until they choose: not Ken's first
words in the app, not Telegram, not the scheduled jobs."""
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ["KEN_HOME"] = tempfile.mkdtemp()  # never a live Ken (see conftest.py)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine import HOME  # noqa: E402
from onboarding import BrainOnboarding, Onboarding  # noqa: E402
from test_hosted import clean_ai, engine, hosted, signed_in  # noqa: E402,F401


async def _noop():
    return None


class Codex:
    active = False

    def __init__(self, connected=False):
        self.connected = connected

    def status(self):
        return {"backend": "codex", "connected": self.connected}

    def stop(self):
        pass


@pytest.fixture
def credits(monkeypatch, hosted, clean_ai):  # noqa: F811 - a Ken in the cloud with Ken AI credits on offer
    monkeypatch.setenv("KEN_INCLUDED_AI_URL", "https://site.example/ai")
    monkeypatch.setenv("KEN_INCLUDED_AI_TOKEN", "credits-tok")


def accounts(home, fresh=True, codex=False):
    claude = Onboarding(home, lambda: True, _noop, lambda: True)  # "connected": the credits
    return BrainOnboarding({"claude": claude, "codex": Codex(codex)}, lambda: "claude", fresh=lambda: fresh)


def test_asked_once_on_a_brand_new_ken_in_the_cloud_only(tmp_path, credits, monkeypatch):
    setup = accounts(tmp_path)
    assert setup.ask_ai() and setup.status()["ask_ai"] is True
    setup.choose_ai("credits")
    assert not setup.ask_ai()
    assert json.loads((tmp_path / "setup.json").read_text())["ai"] == "credits"
    with pytest.raises(ValueError):
        setup.choose_ai("gemini")
    # Not asked: a Ken that has spoken already, their own account already in, or no credits on offer.
    assert not accounts(tmp_path / "a", fresh=False).ask_ai()
    assert not accounts(tmp_path / "b", codex=True).ask_ai()
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-" + "x" * 40)
    assert not accounts(tmp_path / "c").ask_ai()
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN")
    monkeypatch.delenv("KEN_INCLUDED_AI_TOKEN")
    assert not accounts(tmp_path / "d").ask_ai()


def test_never_on_the_mac(tmp_path, credits, monkeypatch):
    monkeypatch.delenv("KEN_PLATFORM")
    assert not accounts(tmp_path).ask_ai()


def test_connecting_their_own_account_on_that_screen_is_the_choice(tmp_path, credits, monkeypatch):
    setup = accounts(tmp_path)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-" + "x" * 40)
    setup._chose("claude")
    assert setup.providers["claude"].ai_choice() == "claude"
    other = accounts(tmp_path / "x")
    other.providers["codex"].connected = True
    other._chose("codex")
    assert other.providers["claude"].ai_choice() == "codex"


async def test_the_app_waits_for_the_choice_then_ken_speaks_first(engine, aiohttp_client, tmp_path, credits, monkeypatch):  # noqa: F811
    greeted = []

    async def first_contact():
        greeted.append(True)

    monkeypatch.setattr(engine, "first_contact", first_contact)
    monkeypatch.setattr(engine, "new_install", lambda: True)
    monkeypatch.setattr(engine, "backend", lambda pid: "claude")
    setup = accounts(tmp_path)
    app, client = await signed_in(engine, aiohttp_client, setup=setup)
    assert (await (await client.get("/api/setup")).json())["ask_ai"] is True
    view = await (await client.get(f"/api/chats/{HOME}")).json()
    assert not greeted and not view.get("busy")  # no first words, no credits spent
    await client.post(f"/api/chats/{HOME}/open")
    await client.post(f"/api/chats/{HOME}/warm")
    assert (await client.post("/api/setup", json={"action": "ai", "ai": "nope"})).status == 400
    r = await (await client.post("/api/setup", json={"action": "ai", "ai": "credits"})).json()
    assert r["ask_ai"] is False and setup.providers["claude"].ai_choice() == "credits"
    view = await (await client.get(f"/api/chats/{HOME}")).json()
    assert view["busy"] is True  # Ken's first words are on the way


async def test_trying_it_free_puts_home_on_claude(engine, aiohttp_client, tmp_path, credits, monkeypatch):  # noqa: F811
    switched = []

    async def set_runtime(pid, backend=None, model=None):
        switched.append((pid, backend))

    monkeypatch.setattr(engine, "backend", lambda pid: "codex")
    monkeypatch.setattr(engine, "set_runtime", set_runtime)
    app, client = await signed_in(engine, aiohttp_client, setup=accounts(tmp_path))
    await client.post("/api/setup", json={"action": "ai", "ai": "credits"})
    assert switched == [(HOME, "claude")]


async def test_the_welcomes_first_task_waits_for_the_choice_then_goes_to_ken_once(engine, aiohttp_client, tmp_path, credits, monkeypatch):  # noqa: F811
    sent, greeted = [], []

    async def send_message(pid, text, files=None, **kw):
        sent.append((pid, text))

    async def first_contact():
        greeted.append(True)

    monkeypatch.setattr(engine, "send_message", send_message)
    monkeypatch.setattr(engine, "first_contact", first_contact)
    monkeypatch.setattr(engine, "new_install", lambda: True)
    monkeypatch.setattr(engine, "backend", lambda pid: "claude")
    setup = accounts(tmp_path)
    app, client = await signed_in(engine, aiohttp_client, setup=setup)
    r = await client.post(f"/api/chats/{HOME}/messages", json={"text": "Start with my inbox", "client_id": "onboarding-first-task"})
    assert r.status == 200 and sent == []  # waits in the chat, nothing spent
    assert [m["text"] for m in (await (await client.get(f"/api/chats/{HOME}")).json())["messages"]] == ["Start with my inbox"]
    assert sent == [] and setup.ask_ai()
    await client.post("/api/setup", json={"action": "ai", "ai": "credits"})
    await client.get(f"/api/chats/{HOME}")
    await client.post(f"/api/setup", json={"action": "ai", "ai": "credits"})
    assert sent == [(HOME, "Start with my inbox")]  # once, on what they chose


async def test_writing_without_choosing_means_ken_ai_credits(engine, aiohttp_client, tmp_path, credits, monkeypatch):  # noqa: F811
    sent = []

    async def send_message(pid, text, files=None, **kw):
        sent.append((pid, text))

    monkeypatch.setattr(engine, "send_message", send_message)
    monkeypatch.setattr(engine, "backend", lambda pid: "claude")
    setup = accounts(tmp_path)
    app, client = await signed_in(engine, aiohttp_client, setup=setup)
    await client.post(f"/api/chats/{HOME}/messages", json={"text": "Start with my inbox", "client_id": "onboarding-first-task"})
    await client.post(f"/api/chats/{HOME}/messages", json={"text": "hello?"})
    assert setup.providers["claude"].ai_choice() == "credits" and not setup.ask_ai()
    assert sent == [(HOME, "Start with my inbox"), (HOME, "hello?")]  # the held one first, then theirs


# ------------------------------------------------------------------ Telegram

class Message:
    message_id = 7

    def __init__(self):
        self.replies = []

    async def reply_text(self, text, **kw):
        self.replies.append(text)

    async def set_reaction(self, *a):
        pass


def telegram_update():
    async def send_action(*a):
        pass

    return SimpleNamespace(effective_message=Message(), effective_chat=SimpleNamespace(id=1, send_action=send_action))


@pytest.fixture
def new_bot(tmp_path, credits, monkeypatch):
    import bot
    monkeypatch.setattr(bot, "ACCOUNTS", accounts(tmp_path))
    monkeypatch.setenv("KEN_KEEPALIVE_URL", "https://site.example/box/checkin")
    sent = []

    async def send_message(pid, text, *a, **kw):
        sent.append(kw.get("prompt"))
        raise SystemExit("stop here")  # the rest of the turn isn't what's tested

    monkeypatch.setattr(bot.ENGINE, "send_message", send_message)
    monkeypatch.setattr(bot.ENGINE, "chat_busy", lambda pid: False)
    monkeypatch.setattr(bot.ENGINE, "backend", lambda pid: "claude")
    return bot, sent


async def test_telegram_first_contact_asks_in_one_line(new_bot):
    bot, sent = new_bot
    for words in ("hi Ken", bot.first_contact_prompt("pressed Start on their phone")):
        update = telegram_update()
        await bot.handle_prompt(update, words)
        assert update.effective_message.replies == [
            "Before I start: reply \"credits\" and I'll get going on Ken AI credits, nothing else to buy. Already pay "
            "for Claude or ChatGPT? I can use it instead: connect it in Settings (https://site.example/ken#/settings/claude)."]
    assert sent == [] and bot.ACCOUNTS.ask_ai()
    assert bot.asking_ai()


def test_no_job_reported_due_until_an_ai_is_picked(new_bot, monkeypatch, tmp_path):
    """The morning brief is due, but a Ken still asking how to think starts nothing (scheduler_tick): the host must
    not be told a job is due, or it keeps the computer awake for a job that never runs."""
    import json
    import time
    bot, _ = new_bot
    jobs, state = tmp_path / "jobs.json", tmp_path / "job-state.json"
    jobs.write_text(json.dumps([{"name": "morning-brief", "time": "07:00", "days": "daily"}]))
    state.write_text(json.dumps({"morning-brief": "2026-10-04 07:00"}))  # a job Ken already knows, ran yesterday
    monkeypatch.setattr(bot, "JOBS_FILE", jobs)
    monkeypatch.setattr(bot, "JOB_STATE_FILE", state)
    monkeypatch.setattr(bot, "all_jobs", lambda: json.loads(jobs.read_text()))
    at = time.mktime(time.strptime("2026-10-05 09:00", "%Y-%m-%d %H:%M"))  # two hours past the brief
    monkeypatch.setattr(bot.time, "time", lambda: at)
    assert bot.asking_ai()
    assert bot.scheduler_tick(time.localtime(at)) == []  # nothing starts
    assert bot.upcoming_job() is None  # and nothing is reported as due
    bot.ACCOUNTS.choose_ai("credits")
    assert not bot.asking_ai() and bot.upcoming_job() == at  # chosen: the missed brief is due now


async def test_telegram_free_starts_ken_on_credits(new_bot):
    bot, sent = new_bot
    update = telegram_update()
    with pytest.raises(SystemExit):
        await bot.handle_prompt(update, "Free!")
    assert bot.ACCOUNTS.providers["claude"].ai_choice() == "credits" and not bot.asking_ai()
    assert sent == [bot.first_contact_prompt("chose to try Ken free, on their phone")]
    assert update.effective_message.replies == []
    for words in ("try it free", "try me free", "FREE", "credits", "Use Ken AI credits"):
        assert bot.FREE_REPLY.fullmatch(words)
    assert not bot.FREE_REPLY.fullmatch("free up my calendar")
