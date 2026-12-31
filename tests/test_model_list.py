"""The model menu's list: a check that fails never shrinks it, and never asks again before the next normal check."""
import os
import time

import pytest

FULL = ["claude-opus-5-6", "claude-sonnet-5-6", "claude-opus-5-5", "claude-haiku-5-5"]
RUNTIME = ["claude-opus-5-5", "claude-sonnet-5-5"]  # the runtime's own list is shorter: no newest models


class _Response:
    def raise_for_status(self):
        pass

    def json(self):
        return {"data": [{"id": m} for m in FULL]}


@pytest.fixture
def lists(monkeypatch, tmp_path):
    """Their own Claude, with every way of asking for models counted. `lists.down` makes the account's list fail."""
    import bot
    import brains
    import codex_brain
    import runtimes

    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "KEN_INCLUDED_AI_TOKEN", "KEN_USE_CREDITS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "own")
    monkeypatch.setattr(bot, "ACCOUNTS", None)
    monkeypatch.setattr(bot, "KEN_HOME", tmp_path)
    monkeypatch.setattr(bot, "models_file", lambda backend: tmp_path / f"models-{backend}")

    class Lists:
        down = False
        fetches = runtime_asks = codex_asks = 0
        claude, codex = tmp_path / "models-claude", tmp_path / "models-codex"

        def a_day_later(self):
            for path in tmp_path.glob("models-*"):
                os.utime(path, (time.time() - 90000,) * 2)

    state = Lists()

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def get(self, *args, **kwargs):
            state.fetches += 1
            if state.down:
                raise OSError("network is down")
            return _Response()

    async def runtime_models():
        state.runtime_asks += 1
        return list(RUNTIME)

    class Codex:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def models(self):
            state.codex_asks += 1
            raise OSError("codex is not answering")

    monkeypatch.setattr(bot.httpx, "AsyncClient", Client)
    monkeypatch.setattr(brains, "claude_models", runtime_models)
    monkeypatch.setattr(codex_brain, "codex_client", Codex)
    monkeypatch.setattr(runtimes, "missing", lambda name: False)
    return state


async def test_a_failed_check_keeps_the_list_and_asks_once_a_day(lists):
    """A good list, the account's list failing all day, the menu opened 100 times: same list, one request."""
    import bot
    assert await bot.model_choices("claude") == FULL
    lists.a_day_later()
    lists.down, lists.fetches = True, 0
    for _ in range(100):
        assert await bot.model_choices("claude") == FULL
    assert lists.fetches == 1 and lists.runtime_asks == 0
    assert lists.claude.read_text() == "\n".join(FULL) + "\n"


async def test_a_failed_check_at_startup_keeps_the_list(lists):
    import bot
    lists.claude.write_text("\n".join(FULL) + "\n")
    lists.down = True
    await bot.refresh_models_file(backend="claude")
    assert bot.available_models("claude") == FULL and lists.runtime_asks == 0


async def test_with_no_list_the_runtime_fills_in_until_the_next_check(lists):
    import bot
    lists.down = True
    for _ in range(100):
        assert await bot.model_choices("claude") == RUNTIME
    assert lists.fetches == 1 and lists.runtime_asks == 1  # still one check a day
    lists.a_day_later()
    lists.down = False
    assert await bot.model_choices("claude") == FULL  # the next normal check brings the account's full list
    assert lists.fetches == 2


async def test_the_full_list_is_back_after_a_failure(lists):
    import bot
    lists.claude.write_text("\n".join(FULL[2:]) + "\n")  # yesterday's list
    lists.down = True
    assert await bot.model_choices("claude") == FULL[2:]
    lists.a_day_later()
    lists.down = False
    assert await bot.model_choices("claude") == FULL


async def test_a_new_login_that_cannot_be_listed_is_asked_once(lists, monkeypatch):
    import bot
    assert await bot.model_choices("claude") == FULL
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "another")
    lists.down, lists.fetches = True, 0
    for _ in range(100):
        assert await bot.model_choices("claude") == FULL
    assert lists.fetches == 1


async def test_codex_keeps_its_list_and_asks_once_a_day(lists):
    import bot
    lists.codex.write_text("gpt-luna\ngpt-sol\n")
    for _ in range(100):
        assert await bot.model_choices("codex") == ["gpt-luna", "gpt-sol"]
    assert lists.codex_asks == 1
    assert lists.codex.read_text() == "gpt-luna\ngpt-sol\n"


async def test_the_model_in_use_is_offered_even_when_the_list_lacks_it(lists, tmp_path):
    import bot
    lists.claude.write_text("\n".join(RUNTIME) + "\n")
    lists.down = True
    (tmp_path / "model").write_text("claude-opus-5-6\n")
    reply = await bot.model()
    assert reply["current"] == "claude-opus-5-6" and reply["choices"] == ["claude-opus-5-6", *RUNTIME]


async def test_two_menus_opening_together_ask_once(lists):
    import asyncio

    import bot
    lists.claude.write_text("\n".join(FULL) + "\n")
    lists.down = True
    assert await asyncio.gather(*(bot.model_choices("claude") for _ in range(10))) == [FULL] * 10
    assert lists.fetches == 1
