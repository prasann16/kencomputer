"""Codex app-server adapter for Ken's persistent conversations."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time

import runtimes
import usage
from brains import AIUnavailable, Brain, Session, describe_tool, give_up
from onboarding import account

log = logging.getLogger("ken")

def codex_client(*, cwd=None, env=None):
    from openai_codex import AsyncCodex, CodexConfig

    extra = dict(env or {})
    if os.environ.get("KEN_CODEX_HOME"):
        extra["CODEX_HOME"] = os.environ["KEN_CODEX_HOME"]
    # An explicit API key uses an environment-backed provider, without replacing
    # the user's saved ChatGPT login in the shared Codex credential store.
    overrides = ()
    if extra.get("OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY"):
        overrides = (
            'model_provider="ken_openai"',
            'model_providers.ken_openai.name="OpenAI"',
            'model_providers.ken_openai.base_url="https://api.openai.com/v1"',
            'model_providers.ken_openai.env_key="OPENAI_API_KEY"',
            'model_providers.ken_openai.wire_api="responses"',
        )
    return AsyncCodex(CodexConfig(
        codex_bin=runtimes.codex_bin(),
        cwd=cwd, env=extra, config_overrides=overrides,
        client_name="ken", client_title="Ken Computer",
    ))


def turn_usage(updates: list[dict], model: str | None) -> list[dict]:
    """What one Codex turn used, from its tokenUsage updates: each has `last` (the call just made)
    and `total` (the thread so far). Codex doesn't price it, so cost_usd is None."""
    if not updates:
        return []
    first, end = updates[0], updates[-1]
    diff = lambda k: max(0, (end["total"].get(k) or 0) - (first["total"].get(k) or 0) + (first["last"].get(k) or 0))
    cached = diff("cachedInputTokens")
    return [{"model": model or "codex-default", "cost_usd": None,
             "input_tokens": max(0, diff("inputTokens") - cached),  # OpenAI counts cached input inside input
             "output_tokens": diff("outputTokens"),
             "cache_read_tokens": cached, "cache_write_tokens": diff("cacheWriteInputTokens")}]


async def read_usage(client) -> dict | None:
    """The ChatGPT plan's usage windows as Codex reports them (rateLimits), or None if it can't say."""
    from openai_codex.generated.v2_all import GetAccountRateLimitsResponse

    try:
        r = await asyncio.wait_for(client._client.request("account/rateLimits/read", {}, response_model=GetAccountRateLimitsResponse), 10)
        return r.rate_limits.model_dump(mode="json", by_alias=True)
    except Exception:
        return None


def mcp_config(servers: dict) -> dict:
    """Translate Ken's Claude-compatible external MCP configuration to Codex."""
    result = {}
    for name, server in servers.items():
        kind = server.get("type", "stdio" if "command" in server else "http")
        if kind == "stdio":
            result[name] = {k: v for k, v in server.items() if k in ("command", "args", "env", "cwd")}
        elif kind in ("http", "sse"):
            if kind == "sse":
                raise ValueError(f"Codex needs a streamable HTTP or stdio MCP server: {name} uses legacy SSE.")
            result[name] = {"url": server["url"]}
            if server.get("headers"):
                result[name]["http_headers"] = server["headers"]
        else:
            raise ValueError(f"MCP server {name} cannot run in Codex ({kind}). Use stdio or HTTP.")
        result[name]["enabled"] = True
    return result


ERROR_STATUS = {"unauthorized": 401, "badRequest": 400, "usageLimitExceeded": 429, "rateLimitExceeded": 429,
                "serverOverloaded": 529, "internalServerError": 500}


def error_status(info) -> int | None:
    """The HTTP status in a Codex error ("unauthorized", or {"httpConnectionFailed": {"httpStatusCode": 503}})."""
    if isinstance(info, str):
        return ERROR_STATUS.get(info)
    if isinstance(info, dict):
        for detail in info.values():
            if isinstance(detail, dict) and detail.get("httpStatusCode"):
                return detail["httpStatusCode"]
    return None


class CodexSession(Session):
    def __init__(self, brain, cwd, system, resume, model_fn=None, mcp_fn=None, env_fn=None):
        self.brain, self.cwd, self.system = brain, cwd, system
        self.model_fn = model_fn or brain.model_fn
        self.mcp_fn = mcp_fn or brain.mcp_factory
        self.env_fn = env_fn
        self.session_id = resume
        self.client = self.thread = self.turn = None
        self.busy = False
        self.last_activity = time.monotonic()
        self._connecting = asyncio.Lock()

    def _model(self):
        model = self.model_fn()
        # Agents created with Claude may still have a Claude-only model override.
        return model if model and not model.startswith("claude-") else None

    async def warm(self):
        from openai_codex import ApprovalMode, Sandbox

        async with self._connecting:
            if self.thread is not None:
                return
            await runtimes.ensure("codex")
            self._account = account("codex")  # the login this session runs on, whatever they switch to later
            client = codex_client(cwd=self.cwd, env=self.env_fn() if self.env_fn else {})
            try:
                await client.__aenter__()
                from openai_codex.generated.v2_all import ConfigReadResponse

                # Config tables merge in app-server. An empty mcp_servers table
                # does not disable the user's servers; explicitly disable them
                # before enabling this Ken agent's selected tools.
                inherited = await client._client.request("config/read", {"cwd": self.cwd, "includeLayers": False},
                                                        response_model=ConfigReadResponse)
                servers = {name: {"enabled": False} for name in inherited.config.model_dump().get("mcp_servers", {})}
                servers.update(mcp_config(self.mcp_fn() if self.mcp_fn else {}))
                options = dict(
                    cwd=self.cwd, model=self._model(),
                    developer_instructions=self.system() if callable(self.system) else self.system,
                    sandbox=Sandbox.full_access, approval_mode=ApprovalMode.deny_all,
                    config={"mcp_servers": servers},
                )
                if self.session_id:
                    # Do not silently discard a conversation on an auth/network failure.
                    thread = await client.thread_resume(self.session_id, **options)
                else:
                    thread = await client.thread_start(**options)
                self.client, self.thread, self.session_id = client, thread, thread.id
            except BaseException:
                await client.close()
                raise

    async def ask(self, prompt, on_text, on_tool=None, on_delta=None):
        await self.warm()
        self.busy = True
        self.last_activity = time.monotonic()
        partial, spoken = {}, set()
        final = None
        completed = False
        self.usage, tokens = [], []  # Codex's token counts as they come in, for what this turn used
        self.heard, retrying = False, None
        try:
            self.turn = await self.thread.turn(prompt, model=self._model())
            async for event in self.turn.stream():
                if not hasattr(event.payload, "model_dump"):
                    continue
                payload = event.payload.model_dump(mode="json", by_alias=True)
                if event.method == "error" and payload.get("willRetry"):
                    # The AI service failed and Codex is about to try again: none of this is progress.
                    error = payload.get("error") or {}
                    status = error_status(error.get("codexErrorInfo"))
                    retrying = retrying or time.monotonic()
                    if give_up(status, "", time.monotonic() - retrying, 0):
                        log.warning("Codex request failed (%s); stopping instead of retrying", error.get("message"))
                        await self.interrupt()
                        raise AIUnavailable(status, error.get("message") or "")
                    continue
                self.heard, self.last_activity = True, time.monotonic()
                if event.method == "item/agentMessage/delta":
                    key = payload["itemId"]
                    partial[key] = partial.get(key, "") + payload["delta"]
                    if on_delta:
                        await on_delta(partial[key])
                elif event.method in ("item/started", "item/completed"):
                    item = payload["item"]
                    kind = item["type"]
                    if event.method == "item/started" and kind == "commandExecution":
                        self._step("Shell", item.get("command"))
                    elif event.method == "item/started" and kind == "mcpToolCall":
                        self._step(str(item.get("tool")), item.get("arguments"))
                    elif event.method == "item/started" and kind == "fileChange":
                        for change in item.get("changes") or []:
                            self._changed(str((change or {}).get("path") or "")[:500])
                        if self.on_step is not None:
                            with contextlib.suppress(Exception):
                                self.on_step("fileChange", {"files": [c.get("path") for c in item.get("changes") or [] if isinstance(c, dict)]})
                    if event.method == "item/started" and on_tool:
                        if kind == "commandExecution":
                            await on_tool(describe_tool("Shell", item))
                        elif kind == "mcpToolCall":
                            await on_tool(describe_tool(item["tool"], item.get("arguments", {})))
                        elif kind in ("fileChange", "webSearch", "imageView"):
                            await on_tool(describe_tool(kind, item))
                    if event.method == "item/completed" and kind == "agentMessage":
                        text = item.get("text", "").strip()
                        if text and item["id"] not in spoken:
                            spoken.add(item["id"])
                            final = text
                            await on_text(text)
                elif event.method == "thread/tokenUsage/updated":
                    tokens.append(payload["tokenUsage"])
                    last = payload["tokenUsage"].get("last") or {}  # the AI call just made, counted as it's made
                    cached = last.get("cachedInputTokens") or 0
                    self.work_tokens += usage.weighed(max(0, (last.get("inputTokens") or 0) - cached),
                                                      last.get("outputTokens") or 0, cached, last.get("cacheWriteInputTokens") or 0)
                elif event.method == "turn/completed":
                    completed = True
                    self.usage = turn_usage(tokens, self._model())
                    turn = payload["turn"]
                    if turn["status"] == "failed":
                        raise RuntimeError((turn.get("error") or {}).get("message") or "Codex turn failed")
                    if turn["status"] == "interrupted":
                        raise asyncio.CancelledError
            if not completed:
                raise RuntimeError("Codex disconnected before the turn completed")
            # Not from a session that began before they switched accounts: its reading is the old account's.
            if (self.brain.on_rate_limit is not None and getattr(self, "_account", "") == account("codex")
                    and (snapshot := await read_usage(self.client))):
                self.brain.on_rate_limit(snapshot)  # the plan's usage after this turn, for /usage and the heads-up
            return final
        except asyncio.CancelledError:
            await self.interrupt()
            raise
        except Exception:
            # A side effect may already have happened. Never replay a failed turn.
            await self.close()
            raise
        finally:
            self.busy = False
            self.turn = None

    async def steer(self, prompt, taken=None):
        if self.turn is None:
            return False
        try:
            await self.turn.steer(prompt)  # rejected once the turn has ended; then it waits its turn
        except Exception:
            return False
        if taken is not None:
            taken()  # Codex takes it into the turn as it arrives: it never waits here
        return True

    async def interrupt(self):
        if self.turn is not None:
            try:
                await self.turn.interrupt()
            except Exception:
                await self.close()

    async def close(self):
        async with self._connecting:
            client, self.client = self.client, None
            self.thread = self.turn = None
            self.busy = False
            if client is not None:
                await client.close()


class CodexBrain(Brain):
    name = "codex"

    def __init__(self, model_fn=lambda: "", *, mcp_factory=None):
        self.model_fn, self.mcp_factory = model_fn, mcp_factory
        self.on_rate_limit = None  # every turn's plan usage reading

    async def usage(self) -> dict | None:
        """Ask Codex for the plan's usage now, for /usage."""
        if runtimes.missing("codex"):
            return None
        client = codex_client()
        try:
            await client.__aenter__()
            snapshot = await read_usage(client)
        except Exception:
            return None
        finally:
            await client.close()
        if snapshot and self.on_rate_limit is not None:
            self.on_rate_limit(snapshot)
        return snapshot

    def session(self, *, cwd, system, resume=None, model_fn=None, mcp_fn=None, env_fn=None):
        return CodexSession(self, cwd, system, resume, model_fn, mcp_fn, env_fn)
