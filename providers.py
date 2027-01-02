"""Other AI providers (DeepSeek, Kimi, GLM, Qwen, MiniMax, OpenRouter) in the model menu.

No harness of Ken's own: each of these serves an Anthropic-compatible address, so Claude Code itself runs on them,
with all of Ken's tools and skills, once it is pointed there (its own ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN
settings). Which providers, addresses and model names is data (data/providers.json), so it moves with an engine
update. A provider shows once its key is saved in Brain, Accounts & passwords (DEEPSEEK_KEY, ...).

A provider's model is named "<provider>/<model>" everywhere in Ken ("deepseek/deepseek-flash"): Claude's and Codex's
own model names never have a slash, so nothing of theirs changes.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Mapping

log = logging.getLogger("ken.providers")
FILE = Path(__file__).resolve().parent / "data/providers.json"
_read: tuple[float, list[dict]] | None = None


def _valid(p) -> bool:
    return (isinstance(p, dict) and all(isinstance(p.get(k), str) and p[k] for k in ("id", "name", "base_url"))
            and "/" not in p["id"] and p["base_url"].startswith("https://")
            and isinstance(p.get("keys"), list) and bool(p["keys"]) and all(isinstance(k, str) and k for k in p["keys"])
            and isinstance(p.get("models"), list)
            and all(isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"] for m in p["models"]))


def providers() -> list[dict]:
    """The providers Ken knows, in menu order. A file that can't be read means none, never a broken menu."""
    global _read
    try:
        changed = FILE.stat().st_mtime
        if _read is None or _read[0] != changed:
            found = json.loads(FILE.read_text()).get("providers", [])
            _read = (changed, [p for p in found if _valid(p)])
        return _read[1]
    except (OSError, ValueError, AttributeError) as e:
        log.warning("couldn't read the providers list: %s", e)
        return []


def key(provider: dict, keys: Mapping[str, str]) -> str:
    """Their key for this provider, from what they saved (first name that has a value), else ""."""
    return next((str(keys[k]).strip() for k in provider["keys"] if str(keys.get(k) or "").strip()), "")


def find(model: str) -> tuple[dict, dict] | None:
    """The provider and model a "<provider>/<model>" name means, or None for Claude's and Codex's own."""
    pid, slash, name = (model or "").partition("/")
    if not slash:
        return None
    for p in providers():
        if p["id"] == pid:
            return next(((p, m) for m in p["models"] if m["id"] == name), None)
    return None


def of(model: str) -> str:
    """Which provider a model runs at: its id, or "" for Claude's own."""
    found = find(model)
    return found[0]["id"] if found else ""


def ready(keys: Mapping[str, str]) -> list[dict]:
    """The providers whose key they have saved."""
    return [p for p in providers() if key(p, keys)]


def models(keys: Mapping[str, str]) -> list[str]:
    """Every model the menu may offer from the providers they have a key for."""
    return [f"{p['id']}/{m['id']}" for p in ready(keys) for m in p["models"]]


def menu(keys: Mapping[str, str]) -> list[dict]:
    """The same, grouped and named for the screens: [{"id", "name", "models": [{"id", "name"}]}]."""
    return [{"id": p["id"], "name": p["name"],
             "models": [{"id": f"{p['id']}/{m['id']}", "name": m.get("name") or m["id"]} for m in p["models"]]}
            for p in ready(keys)]


def sent(model: str) -> str:
    """The model name Claude Code is given: the provider's own, without Ken's prefix. Claude's own pass through."""
    found = find(model)
    return (found[1].get("send") or found[1]["id"]) if found else model


def env(model: str, keys: Mapping[str, str]) -> dict:
    """What points Claude Code at this model's provider; {} for Claude's own models. Their own Claude sign-in and key
    are blanked (Claude Code treats an empty one as not set), so nothing of this chat goes to, or is charged at,
    Anthropic. Raises when the key is gone, so a chat says so instead of quietly running on something else."""
    found = find(model)
    if not found:
        return {}
    provider, entry = found
    secret = key(provider, {**os.environ, **keys})
    if not secret:
        raise ValueError(f"Add your {provider['name']} key as {provider['keys'][0]} in Brain → Accounts & passwords, "
                         f"or pick another model.")
    main = entry.get("send") or entry["id"]
    names = {"model": main, "small": entry.get("small") or provider.get("small") or main}
    out = {
        "ANTHROPIC_BASE_URL": provider["base_url"], "ANTHROPIC_AUTH_TOKEN": secret,
        "ANTHROPIC_API_KEY": "", "CLAUDE_CODE_OAUTH_TOKEN": "",
        "ANTHROPIC_MODEL": main, "ANTHROPIC_DEFAULT_OPUS_MODEL": main, "ANTHROPIC_DEFAULT_SONNET_MODEL": main,
        "ANTHROPIC_DEFAULT_FABLE_MODEL": main, "ANTHROPIC_DEFAULT_HAIKU_MODEL": names["small"],
        "CLAUDE_CODE_SUBAGENT_MODEL": main,
        # Nothing but the AI calls themselves: no update checks or reports to Anthropic from a chat that isn't on it.
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
    for name, value in (provider.get("env") or {}).items():
        if isinstance(name, str) and isinstance(value, str):
            out[name] = value.replace("{model}", names["model"]).replace("{small}", names["small"])
    return out
