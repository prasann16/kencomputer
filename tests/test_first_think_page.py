"""The "How should Ken think?" screen, in a real (headless) Chrome against a real Ken engine (a stand-in AI): a brand-new
Ken in the cloud whose welcome already sent its first task. Ken AI credits come first; Connect Claude and Connect
ChatGPT open their sign-ins and Back returns; choosing credits sends the waiting first task to Ken, and Ken answers.
Skipped where there's no Chrome."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web as aioweb

os.environ.setdefault("KEN_HOME", tempfile.mkdtemp())  # never a live Ken (see conftest.py)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from test_chat_always_on import CHROME, Chrome  # noqa: E402
from test_first_think import Codex  # noqa: E402
from test_hosted import clean_ai, hosted  # noqa: E402,F401

pytestmark = pytest.mark.skipif(not CHROME, reason="no Chrome on this computer")

TEXT = "document.body.innerText"
OPTIONS = "[...document.querySelectorAll('.think-option b')].map((b) => b.textContent).join('|')"


def click(label: str) -> str:
    return f"(() => {{ const b = [...document.querySelectorAll('button')].find((x) => x.textContent.includes({label!r})); if (!b || b.disabled) return false; b.click(); return true; }})()"


@pytest.fixture
def credits(monkeypatch, hosted, clean_ai):  # noqa: F811
    monkeypatch.setenv("KEN_INCLUDED_AI_URL", "https://site.example/ai")
    monkeypatch.setenv("KEN_INCLUDED_AI_TOKEN", "credits-tok")


async def test_choosing_credits_sends_the_welcomes_first_task(tmp_path, credits, monkeypatch):
    from engine import HOME, Engine
    from onboarding import BrainOnboarding, Onboarding
    from test_engine import FakeBrain
    from web import WebApp

    home = tmp_path / "home"
    home.mkdir()
    brain, other = FakeBrain(), FakeBrain()
    brain.name, other.name = "claude", "codex"
    engine = Engine(home, brain, brains={"claude": brain, "codex": other})
    engine.configure_home(home / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    engine.agents_dir.mkdir(); engine.requests_dir.mkdir()
    monkeypatch.setattr(engine, "new_install", lambda: True)

    async def connected():
        return None
    claude = Onboarding(home, lambda: True, connected, lambda: True)  # "connected": the credits

    async def start():  # Claude's sign-in, without running Claude here
        return {"url": "https://claude.ai/oauth/authorize?test=1"}
    monkeypatch.setattr(claude, "start", start)
    codex = Codex()

    async def codex_start():
        return {"url": "https://auth.openai.com/codex/device", "code": "ABCD-1234"}
    codex.start = codex_start
    setup = BrainOnboarding({"claude": claude, "codex": codex}, lambda: engine.backend(HOME), fresh=lambda: True)
    app = WebApp(engine, home, rev="check", setup=setup)
    runner = aioweb.AppRunner(app.build())
    await runner.setup()
    site = aioweb.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    session = aiohttp.ClientSession()
    chrome = Chrome()
    try:
        # The site's welcome sends the first task before the page is ever opened.
        r = await session.post(f"http://127.0.0.1:{port}/api/chats/{HOME}/messages", json={"text": "Sort my inbox", "client_id": "onboarding-first-task"},
                               headers={"authorization": f"Bearer {app.token}"})
        assert r.status == 200, await r.text()
        await chrome.open(session)
        await chrome.call("Page.navigate", url=f"http://127.0.0.1:{port}/login?token={app.token}")
        assert await chrome.until(f"{TEXT}.includes('How should Ken think?')", 10), "the screen didn't show"
        assert await chrome.eval(OPTIONS) == "Use Ken AI credits|Connect Claude|Connect ChatGPT"
        assert "nothing else to buy" in await chrome.eval(TEXT)
        assert not engine.brain.asks, "Ken started before they chose"

        # Connect Claude opens Claude's sign-in and asks for the code; Back returns to the choices.
        assert await chrome.until(click("Connect Claude"), 5)
        assert await chrome.until("!!document.querySelector('.connect input, .connect textarea')", 10), "Claude's sign-in didn't open"
        assert await chrome.until(click("Back"), 5)
        assert await chrome.until(f"{OPTIONS} === 'Use Ken AI credits|Connect Claude|Connect ChatGPT'", 5), "Back didn't return"

        # Connect ChatGPT shows OpenAI's code; Back returns.
        assert await chrome.until(click("Connect ChatGPT"), 5)
        assert await chrome.until(f"{TEXT}.includes('ABCD-1234')", 10), "ChatGPT's code didn't show"
        assert await chrome.until(click("Back"), 5)
        assert await chrome.until(f"{TEXT}.includes('How should Ken think?')", 5)
        assert not engine.brain.asks

        # Ken AI credits: the waiting first task goes to Ken, and its answer shows.
        assert await chrome.until(click("Use Ken AI credits"), 5)
        ok = await chrome.until(f"{TEXT}.includes('Sort my inbox') && {TEXT}.includes('did it')", 15)
        assert ok, f"the first task didn't get an answer: asks={len(engine.brain.asks)} page={(await chrome.eval(TEXT))[:600]!r}"
        await asyncio.sleep(1)
        assert len(engine.brain.asks) == 1, f"Ken was asked {len(engine.brain.asks)} times"
        assert "Sort my inbox" in engine.brain.asks[0]["prompt"]
        assert setup.providers["claude"].ai_choice() == "credits"
        assert not chrome.errors, chrome.errors
    finally:
        if getattr(chrome, "ws", None):
            await chrome.close()
        else:
            chrome.proc.kill()
        await session.close()
        await runner.cleanup()
