"""The chat's top bar says which AI Ken is on (their own Claude or ChatGPT, or Ken AI credits) and switches between
them. Ken AI credits picked while their own plan is at its limit last only until it resets (a pick made then used to
stay for weeks), and a screen asking after the reset finds Ken back on their own."""

import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402
import onboarding  # noqa: E402
from engine import HOME  # noqa: E402
from test_auto_credits import ken, left_on_credits, said  # noqa: E402,F401
from test_switch_by_asking import accounts  # noqa: E402
from web import WebApp, use_ai  # noqa: E402

URL = "/api/chats/home/runtime"
PICKED = "I'm on Ken AI credits until 22:20, when your Claude plan resets. Then I go back to your own Claude."


@pytest.fixture
def bar(ken, aiohttp_client):  # noqa: F811
    """The signed-in app of a hosted Ken with Ken AI credits, their own Claude and their own ChatGPT."""
    ken.credits_model = lambda backend: "claude-haiku-5-5" if backend == "claude" and onboarding.included_ai_in_use() else ""
    ken.usable_brains = lambda: ["claude", "codex"]

    async def start():
        app = WebApp(ken, ken.home, setup=accounts(ken))
        client = await aiohttp_client(app.build())
        await client.get(f"/login?token={app.token}", allow_redirects=False)
        return client
    return start


async def test_the_top_bar_knows_which_ai_is_in_use_and_what_it_can_switch_to(ken, bar):  # noqa: F811
    client = await bar()
    r = await (await client.get(URL)).json()
    assert (r["ai"], r["ais"], r["until"]) == ("claude", ["claude", "codex", "credits"], "")
    r = await (await client.put(URL, json={"ai": "credits"})).json()
    assert (r["ai"], r["credits"], r["until"]) == ("credits", True, "") and os.environ.get("KEN_USE_CREDITS") == "1"
    assert await ken.send_message(HOME, "hi") and ken.brain.asks[-1]["credits"]
    r = await (await client.put(URL, json={"ai": "claude"})).json()
    assert (r["ai"], r["credits"]) == ("claude", False) and "KEN_USE_CREDITS" not in os.environ
    assert await ken.send_message(HOME, "hi") and not ken.brain.asks[-1]["credits"]


async def test_a_chatgpt_chat_switches_to_credits_from_its_own_top_bar(ken, bar):  # noqa: F811
    client = await bar()
    ken.create_agent("Writer", backend="codex")
    pid = next(a["id"] for a in ken.list_agents() if a["name"] == "Writer")
    url = f"/api/chats/{pid}/runtime"
    assert (await (await client.get(url)).json())["ai"] == "codex"
    r = await (await client.put(url, json={"ai": "credits"})).json()
    assert r["ai"] == "credits" and ken.backend(pid) == "claude"  # Ken AI credits run on Claude


async def test_their_own_claude_picked_from_a_chatgpt_chat_leaves_credits(ken, bar):  # noqa: F811
    """Credits, then a ChatGPT model, then Claude again: the chat is on ChatGPT while Claude chats still run on credits
    (credits_on). The menu's Claude means their own, so it leaves credits. A plain Claude pick there did nothing."""
    client = await bar()
    await client.put(URL, json={"ai": "credits"})
    r = await (await client.put(URL, json={"backend": "codex", "model": ""})).json()
    assert (r["ai"], r["credits_on"]) == ("codex", True)
    r = await (await client.put(URL, json={"ai": "claude"})).json()
    assert (r["ai"], r["backend"], r["credits_on"]) == ("claude", "claude", False) and "KEN_USE_CREDITS" not in os.environ
    assert await ken.send_message(HOME, "hi") and ken.brain.asks[-1]["credits"] is False


async def test_without_their_own_claude_the_menu_never_offers_it(ken, bar, monkeypatch):  # noqa: F811
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN")
    onboarding.use_included_ai()
    client = await bar()
    r = await (await client.get(URL)).json()
    assert (r["ai"], r["ais"]) == ("credits", ["codex", "credits"])
    assert (await client.put(URL, json={"ai": "claude"})).status == 400


async def test_a_ken_without_ken_ai_credits_answers_as_before(ken, bar, monkeypatch):  # noqa: F811
    monkeypatch.delenv("KEN_INCLUDED_AI_TOKEN")
    client = await bar()
    assert set(await (await client.get(URL)).json()) == {"backend", "current", "choices", "providers", "credits"}


async def test_credits_picked_at_the_limit_last_until_the_plan_resets(ken, bar):  # noqa: F811
    client = await bar()
    ken.plan.limited["claude"] = True
    assert not await ken.send_message(HOME, "draft my post")  # keeping going is off: Ken stops and says so
    assert "plan's limit" in said(ken)[-1] and not onboarding.included_ai_in_use()
    r = await (await client.put(URL, json={"ai": "credits"})).json()  # so they pick Ken AI credits themselves
    assert (r["ai"], r["until"]) == ("credits", "22:20") and "KEN_USE_CREDITS" not in os.environ  # for now, not for good
    assert said(ken)[-1] == PICKED
    assert await ken.send_message(HOME, "carry on") and ken.brain.asks[-1]["credits"]
    ken.plan.resets.clear()  # 22:20 came
    ken.plan.limited.clear()
    assert await ken.send_message(HOME, "thanks")
    assert not ken.brain.asks[-1]["credits"] and said(ken)[-2:] == ["Back on your own Claude.", "answer on claude"]


async def test_credits_picked_any_other_time_stay_their_choice(ken):  # noqa: F811
    await use_ai(ken, accounts(ken), "credits")
    assert os.environ.get("KEN_USE_CREDITS") == "1" and not ken.credits_until() and said(ken) == []
    ken.back_from_credits()
    assert onboarding.included_ai_in_use()


@pytest.mark.parametrize("screen", [URL, "/api/setup"])
async def test_a_screen_opened_after_the_reset_finds_ken_back_on_their_own(ken, bar, screen):  # noqa: F811
    client = await bar()
    left_on_credits(ken)
    ken.plan.resets["claude"] = "22:20"  # still at its limit: nothing changes
    assert (await (await client.get(URL)).json())["until"] == "22:20" and said(ken) == []
    ken.plan.resets.clear()  # 22:20 came, and nobody has written since
    assert (await client.get(screen)).status == 200
    r = await (await client.get(URL)).json()
    assert (r["ai"], r["until"]) == ("claude", "") and not onboarding.included_ai_in_use()
    assert said(ken) == ["Back on your own Claude."]


# ---- Telegram: /model says what Ken is on and offers the same switch

@pytest.fixture
def telegram(ken, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bot, "ENGINE", ken)
    monkeypatch.setattr(bot, "ACCOUNTS", accounts(ken))
    monkeypatch.setattr(bot, "BRAINS", ken.brains)
    monkeypatch.setattr(bot, "usable_brains", lambda: ["claude", "codex"])


async def test_telegram_model_offers_the_other_ais(ken, telegram):  # noqa: F811
    assert bot.other_ais() == ["codex", "credits"]  # on their own Claude
    await use_ai(ken, bot.ACCOUNTS, "credits")
    assert bot.other_ais() == ["claude", "codex"]
    assert (await bot.model())["reply"] == "Ken is on Ken AI credits, where Ken picks the model."


async def test_telegram_a_tap_on_a_switch_button_switches_and_says_so(ken, telegram, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bot, "ALLOWED_USER_ID", 7)
    message = SimpleNamespace(reply_text=AsyncMock())
    await bot.cmd_model(SimpleNamespace(effective_user=SimpleNamespace(id=7), effective_message=message), SimpleNamespace(args=[]))
    buttons = [(b.text, b.callback_data) for row in message.reply_text.call_args.kwargs["reply_markup"].inline_keyboard for b in row]
    assert buttons[-2:] == [("Use your own ChatGPT", "model:ai:codex"), ("Use Ken AI credits", "model:ai:credits")]

    def tap(data):
        return SimpleNamespace(callback_query=SimpleNamespace(from_user=SimpleNamespace(id=7), data=data, answer=AsyncMock(), edit_message_text=AsyncMock()))
    update = tap("model:ai:credits")
    await bot.on_model_pick(update, None)
    update.callback_query.edit_message_text.assert_awaited_with("✓ Ken now uses Ken AI credits.")
    assert onboarding.included_ai_in_use()
    update = tap("model:ai:claude")
    await bot.on_model_pick(update, None)
    update.callback_query.edit_message_text.assert_awaited_with("✓ Ken now uses your own Claude.")
    assert not onboarding.included_ai_in_use()


async def test_telegram_says_until_when_after_a_switch_at_the_limit(ken, telegram):  # noqa: F811
    left_on_credits(ken)
    ken.plan.resets["claude"] = "22:20"
    assert (await bot.model())["reply"] == "Ken is on Ken AI credits until 22:20, where Ken picks the model."
