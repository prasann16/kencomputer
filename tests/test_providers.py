"""Other AI providers in the model menu (DeepSeek and the like): listed once their key is saved, run by Claude Code
pointed at the provider, and never mixed up with their own Claude."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import providers  # noqa: E402
from engine import HOME, Engine, explain_provider  # noqa: E402
from test_engine import FakeBrain  # noqa: E402

KEY = {"DEEPSEEK_KEY": "sk-theirs"}
FLASH, PRO = "deepseek/deepseek-flash", "deepseek/deepseek-v4-pro"


@pytest.fixture(autouse=True)
def no_keys_from_this_computer(monkeypatch):
    for p in providers.providers():
        for k in p["keys"]:
            monkeypatch.delenv(k, raising=False)


class Claude(FakeBrain):
    name = "claude"


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path, Claude())
    e.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    e.agents_dir.mkdir()
    return e


def test_the_shipped_list_is_sound():
    """Every provider: a name, an https address, a key name, models; and no two the same. A bad entry would be
    dropped quietly, so the file is also read raw."""
    raw = json.loads(providers.FILE.read_text())["providers"]
    listed = providers.providers()
    assert [p["id"] for p in listed] == [p["id"] for p in raw] and listed[0]["id"] == "deepseek"
    assert len({p["id"] for p in listed}) == len(listed)
    names = [k for p in listed for k in p["keys"]]
    assert len(set(names)) == len(names) and all(k.isupper() for k in names)
    assert not {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"} & set(names)
    for p in listed:
        assert p["models"] and len({m["id"] for m in p["models"]}) == len(p["models"])
        for m in p["models"]:
            assert providers.of(f"{p['id']}/{m['id']}") == p["id"]


def test_claudes_own_models_are_left_alone():
    for model in ("", "claude-opus-5-6", "gpt-6.1-sol", "nobody/model", "deepseek/not-a-model"):
        assert providers.env(model, KEY) == {} and providers.of(model) == "" and providers.sent(model) == model


def test_a_provider_model_points_claude_code_at_the_provider_with_their_key():
    env = providers.env(FLASH, KEY)
    assert env["ANTHROPIC_BASE_URL"] == "https://api.deepseek.com/anthropic" and env["ANTHROPIC_AUTH_TOKEN"] == "sk-theirs"
    # their own Claude sign-in and key are blanked: this chat is never sent to, or charged at, Anthropic
    assert env["ANTHROPIC_API_KEY"] == "" and env["CLAUDE_CODE_OAUTH_TOKEN"] == ""
    assert env["ANTHROPIC_MODEL"] == providers.sent(FLASH) == "deepseek-flash[1m]"
    assert env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == env["CLAUDE_CODE_SUBAGENT_MODEL"] == "deepseek-flash"
    assert providers.env(PRO, {"DEEPSEEK_API_KEY": " sk-other \n"})["ANTHROPIC_AUTH_TOKEN"] == "sk-other"  # either name
    assert providers.env(PRO, KEY)["ANTHROPIC_DEFAULT_OPUS_MODEL"] == "deepseek-v4-pro[1m]"


def test_a_missing_key_says_which_one_to_add():
    with pytest.raises(ValueError, match="DEEPSEEK_KEY in Brain"):
        providers.env(FLASH, {"KIMI_KEY": "x"})


def test_only_providers_with_a_key_are_offered():
    assert providers.models({}) == [] and providers.menu({}) == []
    assert providers.models(KEY) == [FLASH, PRO]
    both = providers.menu({**KEY, "OPENROUTER_KEY": "sk-or-x"})
    assert [p["name"] for p in both] == ["DeepSeek", "OpenRouter"]
    assert both[0]["models"][0] == {"id": FLASH, "name": "DeepSeek Flash"}
    assert all(m["id"].startswith("openrouter/") for m in both[1]["models"])


def test_a_broken_list_means_no_other_providers_not_a_broken_menu(tmp_path, monkeypatch):
    bad = tmp_path / "providers.json"
    bad.write_text("{not json")
    monkeypatch.setattr(providers, "FILE", bad)
    monkeypatch.setattr(providers, "_read", None)
    assert providers.providers() == [] and providers.models(KEY) == [] and providers.env(FLASH, KEY) == {}
    bad.write_text(json.dumps({"providers": [{"id": "x", "name": "X", "keys": ["X_KEY"], "base_url": "http://plain", "models": []},
                                             {"id": "ok", "name": "Ok", "keys": ["OK_KEY"], "base_url": "https://ok.example/a",
                                              "models": [{"id": "m"}]}]}))
    monkeypatch.setattr(providers, "_read", None)
    assert [p["id"] for p in providers.providers()] == ["ok"]  # an address that isn't https is never used


def _connect(model, env):
    """What Ken hands Claude Code when a session on this model starts."""
    import claude_agent_sdk
    from brains import ClaudeBrain, ClaudeSession

    seen = {}

    class Client:
        def __init__(self, options):
            seen["options"] = options

        async def connect(self):
            pass

    session = ClaudeSession(ClaudeBrain(), ".", "", None, lambda: model, None, lambda: dict(env))
    real = claude_agent_sdk.ClaudeSDKClient
    claude_agent_sdk.ClaudeSDKClient = Client
    try:
        asyncio.run(session._connect(None))
    finally:
        claude_agent_sdk.ClaudeSDKClient = real
    return session, seen["options"]


def test_claude_code_starts_on_the_provider(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "their-claude")
    session, o = _connect(FLASH, {**KEY, "STRIPE_KEY": "s"})
    assert o.model == "deepseek-flash[1m]" and session.provider == "deepseek" and session.model == FLASH
    assert o.env["ANTHROPIC_BASE_URL"] == "https://api.deepseek.com/anthropic" and o.env["ANTHROPIC_AUTH_TOKEN"] == "sk-theirs"
    assert o.env["CLAUDE_CODE_OAUTH_TOKEN"] == "" and o.env["STRIPE_KEY"] == "s"


def test_claude_code_on_claude_is_as_before():
    session, o = _connect("claude-opus-5-6", {**KEY, "STRIPE_KEY": "s"})
    assert o.model == "claude-opus-5-6" and session.provider == ""
    assert not any(k.startswith(("ANTHROPIC_", "CLAUDE_CODE_OAUTH")) for k in o.env)


async def test_a_session_whose_model_moved_to_another_provider_starts_again():
    """Claude Code is pointed at a provider as it starts, so a model of another provider needs a new one, and a new
    conversation (one provider's isn't handed to another)."""
    from brains import ClaudeBrain, ClaudeSession

    model, opened, set_to = ["claude-opus-5-6"], [], []

    class Client:
        async def set_model(self, m):
            set_to.append(m)

        async def query(self, prompt):
            raise RuntimeError("stop here")

        async def disconnect(self):
            pass

    session = ClaudeSession(ClaudeBrain(), ".", "", "old-conversation", lambda: model[0], None, lambda: dict(KEY))

    async def connect(resume):
        opened.append((model[0], resume))
        session.client, session.model, session.provider = Client(), model[0], providers.of(model[0])

    session._connect = connect

    async def ask():
        with pytest.raises(RuntimeError, match="stop here"):
            await session._ask("hi", None)

    await ask()
    model[0] = FLASH
    await ask()
    model[0] = PRO  # same provider: the same Claude Code, told the new model in the provider's own name
    await ask()
    assert opened == [("claude-opus-5-6", "old-conversation"), (FLASH, None)]
    assert set_to == ["deepseek-v4-pro[1m]"]


def test_the_menu_gets_a_group_per_provider_with_a_key(engine):
    async def claude_only(backend):
        return ["claude-opus-5-6"]

    engine.model_choices = claude_only
    assert "others" not in asyncio.run(engine.runtime(HOME))
    engine.set_key(HOME, "deepseek_key", "sk-theirs")
    out = asyncio.run(engine.runtime(HOME))
    assert [p["name"] for p in out["others"]] == ["DeepSeek"] and "other" not in out
    (engine.home / "model").write_text(FLASH + "\n")
    out = asyncio.run(engine.runtime(HOME))
    assert out["current"] == FLASH and out["other"] == "deepseek"


def test_moving_between_providers_starts_a_fresh_session_that_hears_the_last_messages(engine):
    engine.kv_set(f"session:{HOME}", "claude-conversation")
    (engine.home / "model").write_text("claude-opus-5-6\n")
    engine._moved_provider(HOME)
    assert engine.kv_get(f"session:{HOME}") == "claude-conversation" and not engine.kv_get(f"primer:{HOME}")
    (engine.home / "model").write_text(FLASH + "\n")
    stamp = engine._tools_stamp(HOME)
    engine._moved_provider(HOME)
    assert engine.kv_get(f"session:{HOME}") is None and engine.kv_get(f"primer:{HOME}") == "1"
    assert engine.kv_get(f"provider:{HOME}") == "deepseek"
    engine.kv_set(f"session:{HOME}", "deepseek-conversation")
    (engine.home / "model").write_text(PRO + "\n")  # same provider: the conversation carries on
    engine._moved_provider(HOME)
    assert engine.kv_get(f"session:{HOME}") == "deepseek-conversation"
    (engine.home / "model").write_text("claude-opus-5-6\n")
    assert engine._tools_stamp(HOME) != stamp  # an open chat reopens
    engine._moved_provider(HOME)
    assert engine.kv_get(f"session:{HOME}") is None and engine.kv_get(f"provider:{HOME}") == ""


def test_an_agent_on_a_provider_uses_the_key_saved_in_kens_brain(engine):
    engine.set_key(HOME, "DEEPSEEK_KEY", "sk-theirs")
    agent = engine.create_agent("Helper")["id"]
    assert "DEEPSEEK_KEY" not in engine._session_env(agent)
    engine.update_agent(agent, model=FLASH)
    assert engine._session_env(agent)["DEEPSEEK_KEY"] == "sk-theirs"
    assert engine._session_env(agent, job=True, model=lambda: "claude-opus-5-6").get("DEEPSEEK_KEY") is None


def test_a_failure_names_the_provider_never_claude(engine):
    from brains import AIUnavailable
    deepseek = providers.find(FLASH)[0]
    said = lambda e: explain_provider(e, deepseek)[0]
    assert said(RuntimeError("Failed to authenticate. API Error: 401 Authentication Fails")) == \
        "DeepSeek refused your key. Check DEEPSEEK_KEY in Brain → Accounts & passwords."
    assert "out of credit" in said(RuntimeError("API Error: 402 Insufficient Balance"))
    assert "limiting" in said(RuntimeError("API Error: 429 rate limit reached"))
    assert said(AIUnavailable("API Error: 503 overloaded")) == "DeepSeek isn't answering just now."
    with pytest.raises(ValueError) as gone:
        providers.env(FLASH, {})
    assert said(gone.value).startswith("Add your DeepSeek key as DEEPSEEK_KEY")
    (engine.home / "model").write_text(FLASH + "\n")
    msg, action = engine.explain(RuntimeError("API Error: 401 nope"), HOME)
    assert msg.startswith("DeepSeek refused") and action == "retry" and "Claude" not in msg
    # a job on its own model: what failed is that model's AI, whatever the chat is on
    assert engine.explain(RuntimeError("API Error: 401 nope"), HOME, model="claude-opus-5-6")[0] == "Your Claude connection stopped working."
    (engine.home / "model").write_text("claude-opus-5-6\n")
    assert engine.explain(RuntimeError("API Error: 401 nope"), HOME, model=FLASH)[0].startswith("DeepSeek refused")
    assert engine.explain(RuntimeError("API Error: 401 nope"), HOME)[0] == "Your Claude connection stopped working."


@pytest.fixture
def menu(monkeypatch, tmp_path, engine):
    import bot

    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "KEN_INCLUDED_AI_TOKEN", "KEN_USE_CREDITS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(bot, "ENGINE", engine)
    monkeypatch.setattr(bot, "ACCOUNTS", None)
    monkeypatch.setattr(bot, "KEN_HOME", tmp_path)
    monkeypatch.setattr(bot, "models_file", lambda backend: tmp_path / f"models-{backend}")
    for backend in ("claude", "codex"):
        (tmp_path / f"models-{backend}").write_text(f"{backend}-big\n{backend}-small\n")
        (tmp_path / f"models-{backend}.from").write_text(bot.models_login(backend) + "\n")  # checked today: no request
    return bot


async def test_the_model_list_has_the_providers_models_after_claudes_own(menu, engine):
    assert await menu.model_choices("claude") == ["claude-big", "claude-small"]
    engine.set_key(HOME, "DEEPSEEK_KEY", "sk-theirs")
    assert await menu.model_choices("claude") == ["claude-big", "claude-small", FLASH, PRO]
    assert await menu.model_choices("codex") == ["codex-big", "codex-small"]
    (engine.home / "model").write_text(FLASH + "\n")
    engine.remove_key(HOME, "DEEPSEEK_KEY")
    assert await menu.model_choices("claude") == ["claude-big", "claude-small"]
    assert engine.model_choice(HOME) == ""  # the key is gone: Ken's chat is back on Claude's default, not stuck


async def test_with_no_claude_connected_the_providers_models_are_still_offered(menu, engine, monkeypatch):
    monkeypatch.setattr(menu, "ACCOUNTS", object())
    monkeypatch.setattr(menu, "usable_brains", lambda: ["codex"])
    assert await menu.model_choices("claude") == []
    engine.set_key(HOME, "DEEPSEEK_KEY", "sk-theirs")
    assert await menu.model_choices("claude") == [FLASH, PRO]


async def test_slash_model_switches_to_a_provider_model(menu, engine):
    engine.set_key(HOME, "DEEPSEEK_KEY", "sk-theirs")
    listed = await menu.model("")
    assert FLASH in listed["choices"]
    assert (await menu.model("v4-pro"))["reply"] == f"✓ {PRO} — from the next task."
    assert engine.model_for(HOME) == PRO
