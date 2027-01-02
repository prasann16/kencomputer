"""Brains — the model that does the thinking, behind one small interface.

The engine never talks to a model SDK directly: it asks a Brain for a Session
and feeds it prompts. Claude Code is the first brain; another model or agent
runtime plugs in by implementing Brain.session() and the Session methods.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import json
import re
import shlex
import os
import sys
import time
from collections import deque
from pathlib import Path
from typing import Awaitable, Callable

import providers
import runtimes
import usage
from joblogs import changed_path

log = logging.getLogger("ken")
# Claude Code's error when a model is newer than it supports ("...does not support this model;
# version X or newer is required"). Ken retries on the default model instead of showing it.
NEEDS_NEWER_CLI = "does not support this model"
TOO_NEW = object()
# When the AI service fails, the brain's own runtime retries for minutes while Ken looks like it's thinking.
# Ken stops at once on an answer that won't change (a refused key, no credit) and after RETRY_LIMIT seconds
# of retrying anything else (busy, down, unreachable), and says so.
FINAL_STATUSES = {400, 401, 402, 403, 404}
RETRY_LIMIT = 20


class AIUnavailable(RuntimeError):
    """The AI service didn't answer: `status` is its HTTP status (None when it couldn't be reached)."""

    def __init__(self, status: int | None, error: str = ""):
        self.status, self.error = status, error or ""
        super().__init__(f"AI request failed ({status or 'no connection'}): {error}")


def give_up(status: int | None, error: str, retrying_for: float, next_wait: float) -> bool:
    """Whether to stop retrying an AI request now rather than keep the person waiting."""
    final = status in FINAL_STATUSES or error in ("authentication_failed", "billing_error", "invalid_request")
    return final or retrying_for + next_wait > RETRY_LIMIT

OnText = Callable[[str], Awaitable[None]]
OnTool = Callable[[str], Awaitable[None]]


class Session:
    """One ongoing conversation with a brain, working in one folder."""

    session_id: str | None = None
    busy: bool = False
    last_activity: float = 0.0  # monotonic time the brain was last heard from; the engine stops a silent one
    heard: bool = False  # whether this ask got anything from the AI yet; the engine stops one that never answers
    context_tokens: int = 0  # how much the conversation sent to the AI on its last call (0: the brain doesn't say)
    context_window: int = 0  # how much the model can take at once (0: unknown)
    # What the last ask used, one row per model: model, cost_usd (None when the brain can't price it)
    # and token counts. Empty when the brain didn't say.
    usage: list[dict] = []
    # What a background job's safety net reads (engine.guarded), kept up to date while the brain works:
    # tokens used since this session opened, weighed by what they cost (usage.weighed), and how many times in a row
    # the brain has just done the very same step (the same tool with the same input).
    work_tokens: float = 0.0
    same_steps: int = 0
    _last_step: str = ""

    files_changed: tuple = ()  # the files this session's steps wrote, newest last (a job's state shows them)
    on_step = None  # (name, args) -> None: each step as it's taken, with its input (a job's log)

    def _step(self, name: str, args) -> None:
        """Note a step the brain took, to tell a loop (the same one over and over) from work, the files it writes, and
        pass it to on_step."""
        self._changed(changed_path(name, args))
        if self.on_step is not None:
            try:
                self.on_step(name, args)
            except Exception as e:
                log.warning("job log step: %s", e)
        try:
            step = name + json.dumps(args, sort_keys=True, default=str)
        except (TypeError, ValueError):
            step = name + repr(args)
        self.same_steps = self.same_steps + 1 if step == self._last_step else 1
        self._last_step = step

    def _changed(self, path: str) -> None:
        if not path:
            return
        files = self.__dict__.setdefault("files_changed", [])
        if path in files:
            files.remove(path)
        files.append(path)
        del files[:-50]

    async def ask(
        self, prompt: str, on_text: OnText, on_tool: OnTool | None = None, on_delta: OnText | None = None
    ) -> str | None:
        """Send a prompt; stream each finished utterance to on_text, each action
        to on_tool, and the utterance being written so far to on_delta.
        Returns the final text, or None if nothing was said."""
        raise NotImplementedError

    async def warm(self) -> None:
        """Get ready to answer (connect, spawn a process) before the first prompt."""

    async def steer(self, prompt: str, taken=None) -> bool:
        """Add a message to the turn that's running, the way Claude Code takes messages while it works.
        False when there's no turn it can join; the engine then answers it after this one.
        `taken()` is called once the AI has read it (or will never: the turn ended without it)."""
        return False

    async def read_now(self) -> bool:
        """Stop the step that's running so the messages waiting in this turn are read now, not at the next step.
        Unlike interrupt (Stop), the waiting messages are kept and answered. False when nothing is waiting."""
        return False

    async def interrupt(self) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError


class Brain:
    name = "base"

    def session(
        self,
        *,
        cwd: str,
        system: str | Callable[[], str],
        resume: str | None = None,
        model_fn: Callable[[], str] | None = None,
        mcp_fn: Callable[[], dict] | None = None,
        env_fn: Callable[[], dict] | None = None,
    ) -> Session:
        raise NotImplementedError


# What a step looks like to the person: plain words, never a command line. Ken's people aren't developers, and the
# same line shows in the app, in Telegram and on the Mac, so it's made here once.
_SHELL_WORDS = [  # (any of these in the command, what it means), first match wins
    (("--cards",), "Choosing a layout"),
    (("--canvas",), "Drawing it for you"),
    (("--video-render",), "Rendering your video"),
    (("--video-stills",), "Checking how the video looks"),
    (("--video-cut",), "Editing your video"),
    (("transcribe",), "Transcribing"),
    (("remotion", "npx remotion"), "Rendering your video"),
    (("curl ", "wget ", "http://", "https://"), "Checking online"),
    (("pip ", "npm install", "npm i ", "uv pip", "apt-get"), "Installing what it needs"),
    (("git ",), "Updating files"),
    (("ls ", "find ", "cat ", "head ", "tail ", "grep "), "Looking through files"),
    (("rm ", "mv ", "cp ", "mkdir "), "Tidying up files"),
]
_TOOL_WORDS = {
    "Read": "Reading", "Write": "Writing", "Edit": "Editing", "MultiEdit": "Editing", "NotebookEdit": "Editing",
    "Grep": "Looking through files", "Glob": "Looking through files", "LS": "Looking through files",
    "WebSearch": "Searching the web", "WebFetch": "Reading a web page", "Task": "Getting help with part of this",
    "Agent": "Getting help with part of this", "TodoWrite": "Planning the steps", "Skill": "Using a skill",
    "transcribe_media": "Transcribing",
}


def describe_tool(name: str, args: dict) -> str:
    """One plain line for an agent action: 'Editing your video', 'Reading invoice.pdf', 'Searching the web for …'."""
    args = args if isinstance(args, dict) else {}
    text = lambda key: " ".join(str(args.get(key) or "").split())
    if text("description"):
        # The AI's own words for this step ("Find past ornament notes", "Draw the ornament steps"): about their thing,
        # where a word list can only guess from the command (a page written with `cat >` read as "Looking through files").
        return text("description")[:110]
    if name in ("Bash", "Shell", "shell", "local_shell", "exec_command", "command_execution"):
        raw = args.get("command")
        command = " ".join(map(str, raw)) if isinstance(raw, list) else text("command") or text("cmd")
        low = f" {command.lower()} "
        if "ffmpeg" in low or "ffprobe" in low:  # the same tool turns a phone's HEIC photo into a JPG: say what it's on
            if re.search(r"\.(mp4|mov|m4v|webm|mkv|avi)\b", low):
                return "Editing your video"
            if re.search(r"\.(heic|heif|jpe?g|png|webp|gif)\b", low):
                return "Looking at your picture"
            if re.search(r"\.(m4a|mp3|wav|ogg|oga|opus|aac|flac)\b", low):
                return "Listening to the recording"
            return "Editing your video"
        for needles, words in _SHELL_WORDS:
            if any(n in low for n in needles):
                return words
        return "Working on it"
    if name.startswith("mcp__"):  # mcp__apps__GMAIL_SEND_EMAIL -> "Using Gmail"
        tool = name.split("__")[-1]
        if tool in _TOOL_WORDS:  # Ken's own (mcp__media__transcribe_media)
            return _TOOL_WORDS[tool]
        low = tool.lower()
        if "search" in low and not tool.isupper():  # a web search tool (mcp__exa__web_search_exa)
            query = re.sub(r"\bcategory:\S+\s*", "", text("query"))
            return f"Searching the web for {query[:80]}" if query else "Searching the web"
        if "fetch" in low or "crawl" in low:
            return "Reading a web page"
        if tool.startswith("COMPOSIO_"):  # the apps' own helper: the app is in what it was asked to run
            slugs = re.findall(r"\b([A-Z][A-Z0-9]+)_[A-Z0-9_]+\b", json.dumps(args))
            apps = [x for x in slugs if x != "COMPOSIO"]
            return f"Using {apps[0].capitalize()}" if apps else "Using your apps"
        app = tool.split("_")[0].capitalize() if tool.isupper() else ""
        return f"Using {app}" if app else "Using your apps"
    words = _TOOL_WORDS.get(name)
    if words is None:
        return "Working on it"
    if name == "Write" and re.search(r"\.(html?|svg)$", text("file_path").lower()):
        return "Drawing it for you"  # a page to show them (canvas.py), not a file they'd open
    for key in ("file_path", "path"):
        if text(key):
            return f"{words} {text(key).rsplit('/', 1)[-1][:80]}"
    if name == "WebSearch" and text("query"):
        return f"{words} for {text('query')[:80]}"
    if name == "WebFetch" and text("url"):
        from urllib.parse import urlparse
        host = urlparse(text("url")).netloc
        return f"Reading {host}" if host else words
    if name == "Skill" and text("skill"):
        return f"Using its {text('skill').split(':')[-1].replace('-', ' ')} skill"
    return words


def spent_since(now: dict | None, before: dict | None) -> list[dict]:
    """What each model used between two of Claude Code's running totals (its modelUsage, which keeps
    counting across messages and resumes), one row per model that used anything."""
    rows = []
    for model, u in (now or {}).items():
        b = (before or {}).get(model) or {}
        if (u.get("costUSD") or 0) < (b.get("costUSD") or 0):
            b = {}  # Claude Code started counting again
        diff = lambda k: max(0, (u.get(k) or 0) - (b.get(k) or 0))
        row = {"model": model, "cost_usd": round(diff("costUSD"), 6),
               "input_tokens": diff("inputTokens"), "output_tokens": diff("outputTokens"),
               "cache_read_tokens": diff("cacheReadInputTokens"), "cache_write_tokens": diff("cacheCreationInputTokens")}
        if any(v for k, v in row.items() if k != "model"):
            rows.append(row)
    return rows


def held_hooks(env: dict) -> dict | None:
    """In a chat (its env has KEN_HOLD_AFTER), every command runs through held.py: one still going after that many
    seconds carries on by itself and the chat is free; Ken's engine tells the chat when it ends. Background jobs
    don't have it: their commands run as long as they take."""
    after, held = env.get("KEN_HOLD_AFTER"), env.get("KEN_HELD_DIR")
    if not after or not held or sys.platform == "win32":  # held.py runs commands with bash; Windows Ken is parked
        return None
    # Not in the Mac app, for now. held.py runs the command in a plain bash, where Claude Code's own rg, grep and find
    # (shell functions that skip what shouldn't be searched and are many times faster) don't exist: rg isn't found
    # at all, and a grep or find crawls the whole work folder with the system's. On a Mac with a 31 GB work folder a
    # simple search ran 17 minutes. There a chat's commands run straight through Claude Code, as they did before.
    if getattr(sys, "frozen", False) and not os.environ.get("KEN_HOLD_IN_APP"):
        return None
    from claude_agent_sdk import HookMatcher

    # In the Mac app sys.executable is Ken's own program, not Python: handed a script it started a second Ken, which
    # waited forever for the first to stop, so every command in a chat hung. It runs held.py itself with --held.
    runner = (sys.executable, "--held") if getattr(sys, "frozen", False) else (sys.executable, str(Path(__file__).with_name("held.py")))

    async def hold(data, _tool_use_id, _context):
        tool = data.get("tool_input") or {}
        command = tool.get("command")
        if not isinstance(command, str) or not command.strip():
            return {}
        wrapped = " ".join(shlex.quote(p) for p in (*runner, held, env.get("KEN_CHAT", "home"), after,
                                                    base64.b64encode(command.encode()).decode()))
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                       "updatedInput": {**tool, "command": wrapped}}}

    return {"PreToolUse": [HookMatcher(matcher="Bash", hooks=[hold])]}


class ClaudeSession(Session):
    """A persistent Claude Code session (Agent SDK): no per-message cold start."""

    def __init__(self, brain: "ClaudeBrain", cwd: str, system, resume: str | None, model_fn=None, mcp_fn=None, env_fn=None) -> None:
        self.brain = brain
        self.model_fn = model_fn or brain.model_fn  # an agent may choose its own model
        self.mcp_fn = mcp_fn or brain.mcp_factory  # and its own tools
        self.env_fn = env_fn  # and its own keys, as environment variables
        self.cwd = cwd
        self.system = system
        self.session_id = resume
        self.client = None
        self.model = ""
        self.provider = ""  # whose AI this Claude Code talks to: "" Anthropic's, else a provider from providers.py
        self.busy = False
        self.last_activity = time.monotonic()
        self.usage: list[dict] = []
        # Claude Code's running totals so far, to tell what each message added. A resumed session's
        # totals include its past, so they're unknown (None) until the engine passes in the saved ones.
        self.spent: dict | None = None if resume else {}
        self.stderr: deque[str] = deque(maxlen=40)  # Claude Code's own error output, logged when a turn fails
        self._heard = False
        self._connecting = asyncio.Lock()
        # Messages sent into the running turn that Claude Code hasn't taken in yet (it echoes each one it takes).
        self._waiting: list[str] = []
        self._taken: list = []  # for each waiting message, what to call once it's read (or dropped)
        self._stopping = self._ended = False
        self._on_credits = False

    def _same_account(self) -> bool:
        """Whether this session still runs on the login in use now: after a switch its usage readings are the old
        account's, and kept they'd say the new one is at a limit it never hit."""
        from onboarding import account

        return getattr(self, "_account", "") == account("claude")

    async def _connect(self, resume: str | None) -> None:
        from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
        from onboarding import account, included_ai_in_use

        await runtimes.ensure("claude")
        system = self.system() if callable(self.system) else self.system
        # On Ken AI credits while their own Claude stays connected (picked in Settings → AI): their own sign-in and key
        # are blanked for Claude Code (it treats an empty one as not set), so only the credits are used or charged.
        self._on_credits = included_ai_in_use()
        self._account = account("claude")  # the login this session runs on from here, whatever they switch to later
        credits = {"CLAUDE_CODE_OAUTH_TOKEN": "", "ANTHROPIC_API_KEY": ""} if self._on_credits else {}
        model = self.model_fn()
        env = {**(self.env_fn() if self.env_fn else {}), **credits, "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"}
        # Another provider's model (DeepSeek, ...): the same Claude Code, pointed at that provider with their key for
        # it, which is among the chat's keys. Set as the process starts, so a chat that moves between providers
        # reopens (_ask); it never reaches Anthropic, nor uses their Claude sign-in.
        env |= providers.env(model, env)
        options = ClaudeAgentOptions(
            system_prompt={"type": "preset", "preset": "claude_code", "append": system},
            permission_mode=self.brain.permission_mode,
            can_use_tool=self.brain.can_use_tool,
            mcp_servers=self.mcp_fn() if self.mcp_fn else {},
            # No Claude Code background helpers: their results arrive after Ken's reply has ended and are
            # lost. Long work goes to Ken's own background jobs, which report back (engine.start_run).
            env=env,
            hooks=held_hooks(env),
            include_partial_messages=True,
            cwd=self.cwd,
            model=providers.sent(model) or None,
            resume=resume,
            # One message can carry a browser screenshot or a page snapshot; the SDK's 1 MB default
            # dropped the whole turn ("JSON message exceeded maximum buffer size").
            max_buffer_size=64 * 1024 * 1024,
            stderr=self.stderr.append,
            # Ken is the same on every computer: none of this Mac's own Claude Code settings,
            # plugins, CLAUDE.md or MCP servers, only the tools Ken passes in.
            setting_sources=[],
            strict_mcp_config=True,
            plugins=self.brain.plugins,  # Ken's skills (~/.ken/skills), the same in every chat
            # Echo each message as Claude Code takes it in, so Ken knows when a message sent mid-turn
            # was answered in this turn or still has a turn of its own coming.
            extra_args={"replay-user-messages": None},
        )
        self.client = ClaudeSDKClient(options=options)
        await self.client.connect()
        self.model, self.provider = model, providers.of(model)

    async def _ensure(self) -> None:
        async with self._connecting:
            await self._ensure_locked()

    async def _ensure_locked(self) -> None:
        if self.client is not None:
            return
        try:
            await self._connect(self.session_id)
        except Exception as e:
            self.client = None
            if not self.session_id:
                raise
            log.warning("resume failed (%s) — starting fresh", e)
            self.session_id, self.spent = None, {}
            await self._connect(None)

    async def warm(self) -> None:
        await self._ensure()

    async def ask(self, prompt, on_text, on_tool=None, on_delta=None):
        from claude_agent_sdk import CLIConnectionError, ProcessError

        try:
            return await self._ask_once(prompt, on_text, on_tool, on_delta)
        except (CLIConnectionError, ProcessError) as e:
            # Claude Code's process was gone before it said or did anything (it was killed, or
            # died between messages): start it again and ask once more. Never after it started
            # working, since it may already have sent or posted something.
            if self._heard:
                raise
            log.warning("Claude Code wasn't running (%s); starting it again", e)
            await self.close()
            return await self._ask_once(prompt, on_text, on_tool, on_delta)

    async def _ask_once(self, prompt, on_text, on_tool=None, on_delta=None):
        final = await self._ask(prompt, on_text, on_tool, on_delta)
        if final is TOO_NEW:  # the model needs a newer Claude Code: answer on the default instead
            log.warning("model %s needs a newer Claude Code; using the default until Ken updates", self.model)
            self.brain.unsupported.add(self.model)
            final = await self._ask(prompt, on_text, on_tool, on_delta)
        return None if final is TOO_NEW else final

    async def _ask(self, prompt, on_text, on_tool=None, on_delta=None):
        import claude_agent_sdk
        from claude_agent_sdk import (AssistantMessage, ResultMessage, StreamEvent, SystemMessage, TextBlock, ToolUseBlock,
                                      UserMessage)

        RateLimitEvent = getattr(claude_agent_sdk, "RateLimitEvent", ())  # SDKs before 0.2.16x don't have it

        await self._ensure()
        model = self.model_fn()
        if model in self.brain.unsupported:
            model = ""
        if providers.of(model) != self.provider:
            # The model now belongs to another provider than this Claude Code was started for (the engine reopens a
            # chat for that itself; this is a job whose chat changed model under it). A new one, and a new
            # conversation: what one provider wrote can't be handed to another as its own.
            await self.close()
            self.session_id, self.spent = None, {}
            await self._ensure()
        elif model != self.model:
            await self.client.set_model(providers.sent(model) or None)
            self.model = model
        self.busy, self._heard, self.heard = True, False, False
        self._read()
        self._stopping, self._ended = False, False
        retrying, failed = None, None  # when Claude Code started retrying the AI, and why Ken stopped it
        self.usage = []
        self.last_activity = time.monotonic()
        last_text = ""
        final = None
        partial = ""
        call_out, helpers = 0, {}  # output tokens counted for the AI call under way; each helper's tokens so far
        starting = {"name": "", "json": "", "said": set()}  # a step the AI is still writing (a 30-second page)
        try:
            await self.client.query(prompt)
            async for msg in self._messages():
                if isinstance(msg, SystemMessage) and msg.subtype == "api_retry":
                    # The AI service failed and Claude Code is about to try again: none of this is progress.
                    status, error = msg.data.get("error_status"), str(msg.data.get("error") or "")
                    retrying = retrying or time.monotonic()
                    if failed is None and give_up(status, error, time.monotonic() - retrying,
                                                  (msg.data.get("retry_delay_ms") or 0) / 1000):
                        log.warning("AI request failed (%s %s); stopping instead of retrying", status, error)
                        failed = AIUnavailable(status, error)
                        await self.client.interrupt()
                    continue
                # Only the AI itself counts as an answer: a message of theirs echoed back (sent while it waited) or
                # Claude Code's own notices don't, or a request that never got an answer would look alive.
                if isinstance(msg, (StreamEvent, AssistantMessage, ResultMessage)):
                    self._heard = self.heard = True
                if not (isinstance(msg, SystemMessage) and msg.subtype in ("init", "status")):
                    self.last_activity = time.monotonic()
                # Save the session as soon as it exists, not only when a long
                # task finishes. An interrupted attempt can then resume too.
                sid = msg.data.get('session_id') if isinstance(msg, SystemMessage) else getattr(msg, 'session_id', None)
                if sid:
                    self.session_id = sid
                if isinstance(msg, RateLimitEvent):  # the plan's usage changed: Ken keeps it for /usage and alerts
                    # On Ken AI credits they aren't about their own plan: kept, they'd say its limit had cleared.
                    if self.brain.on_rate_limit is not None and not self._on_credits and self._same_account():
                        info = msg.rate_limit_info
                        self.brain.on_rate_limit(info.raw or {"status": info.status, "resetsAt": info.resets_at,
                                                              "rateLimitType": info.rate_limit_type, "utilization": info.utilization})
                    continue
                if isinstance(msg, SystemMessage) and msg.subtype in ("task_progress", "task_notification"):
                    # A helper's own AI calls aren't in this stream: only its running total is, here.
                    total = ((msg.data or {}).get("usage") or {}).get("total_tokens") or 0
                    task = (msg.data or {}).get("task_id") or ""
                    if isinstance(total, (int, float)) and total > helpers.get(task, 0):
                        self.work_tokens += total - helpers.get(task, 0)
                        helpers[task] = total
                if isinstance(msg, StreamEvent):
                    ev = msg.event or {}
                    if ev.get("type") == "message_start":
                        partial = ""
                        u = (ev.get("message") or {}).get("usage") or {}
                        self.context_tokens = sum(u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                        # Each AI call is counted as it's made (the totals in ResultMessage come only when the whole
                        # turn ends, hours later for a job): what it read here, what it wrote in message_delta.
                        call_out = u.get("output_tokens") or 0
                        self.work_tokens += usage.weighed(u.get("input_tokens") or 0, call_out, u.get("cache_read_input_tokens") or 0,
                                                          u.get("cache_creation_input_tokens") or 0)
                    elif ev.get("type") == "message_delta":
                        out = (ev.get("usage") or {}).get("output_tokens") or 0
                        self.work_tokens += usage.weighed(output=max(0, out - call_out))
                        call_out = max(call_out, out)
                    elif ev.get("type") == "content_block_delta" and (ev.get("delta") or {}).get("type") == "text_delta":
                        partial += ev["delta"].get("text", "")
                        if on_delta is not None and msg.parent_tool_use_id is None:
                            await on_delta(partial)
                    elif on_tool is not None and msg.parent_tool_use_id is None:
                        # The step shows as soon as the AI starts it: what it is, once its first words say so.
                        block = ev.get("content_block") or {}
                        if ev.get("type") == "content_block_start" and block.get("type") == "tool_use":
                            starting.update(name=block.get("name") or "", json="")
                        elif ev.get("type") == "content_block_delta" and (ev.get("delta") or {}).get("type") == "input_json_delta" and starting["name"]:
                            starting["json"] += ev["delta"].get("partial_json", "")
                            args = {k: v for k, v in re.findall(r'"(file_path|path|description|query|skill)"\s*:\s*"((?:[^"\\]|\\.)*)"', starting["json"][:2000])}
                            if args:
                                said = describe_tool(starting["name"], args)
                                if said not in starting["said"]:
                                    starting["said"].add(said)
                                    await on_tool(said)
                    continue
                if isinstance(msg, UserMessage):
                    said = msg.content if isinstance(msg.content, str) else "\n".join(
                        b.text for b in msg.content if isinstance(b, TextBlock))
                    if msg.parent_tool_use_id is None and said in self._waiting:
                        self._read(self._waiting.index(said))
                        if self._stopping:
                            await self.client.interrupt()  # they stopped: a message sent mid-turn starts no new work
                    continue
                if isinstance(msg, AssistantMessage):
                    if getattr(msg, "error", None):
                        continue  # Claude Code's own "API Error: …" line: the turn fails and Ken says it in plain words
                    for block in msg.content:
                        if isinstance(block, ToolUseBlock) and getattr(msg, "parent_tool_use_id", None) is None:
                            self._step(block.name, block.input)
                        if isinstance(block, ToolUseBlock) and on_tool is not None:
                            said = describe_tool(block.name, block.input)
                            if said not in starting["said"]:  # not already shown when it started
                                await on_tool(said)
                    starting.update(name="", json="", said=set())
                    text = "\n".join(
                        b.text for b in msg.content if isinstance(b, TextBlock) and b.text
                    ).strip()
                    if NEEDS_NEWER_CLI in text:
                        final = TOO_NEW
                        continue
                    if text and text != last_text:
                        last_text = final = text
                        await on_text(text)
                elif isinstance(msg, ResultMessage):
                    if msg.session_id:
                        self.session_id = msg.session_id
                    if msg.model_usage is not None:
                        self.context_window = max([(u or {}).get("contextWindow") or 0 for u in msg.model_usage.values()] + [self.context_window])
                        if self.spent is not None:
                            self.usage += spent_since(msg.model_usage, self.spent)
                        self.spent = msg.model_usage
                    result = (msg.result or "").strip()
                    if failed is not None:
                        raise failed
                    if NEEDS_NEWER_CLI in result or final is TOO_NEW:
                        final = TOO_NEW
                    elif msg.is_error and getattr(msg, 'terminal_reason', None) not in {'aborted_streaming', 'aborted_tools'}:
                        raise RuntimeError(result or f"Claude ended without completing the turn ({msg.subtype}).")
                    elif result and result != last_text:
                        final = result
                        await on_text(result)
                    # A message they sent near the end gets a turn of its own: keep reading until it's answered.
                    if not self._waiting:
                        self.busy = False
                        break
                    self._ended = True
        except Exception:
            if self.stderr:
                log.warning("Claude Code said:\n%s", "\n".join(self.stderr))
            raise
        finally:
            self.busy = False
            self._read()  # the turn is over: nothing is waiting in it any more
        return final

    def _read(self, i: int | None = None) -> None:
        """A waiting message was read (or, with no `i`, none of them ever will be): it stops waiting, and whoever sent
        it hears."""
        took = [self._taken.pop(i)] if i is not None else self._taken[:]
        if i is not None:
            self._waiting.pop(i)
        else:
            self._waiting.clear()
            self._taken.clear()
        for done in took:
            if done is not None:
                done()

    async def _messages(self):
        """Claude Code's messages for this ask. Between a turn's end and the turn of a message still waiting,
        give up after 30 seconds of silence, so a message Claude Code dropped never leaves Ken waiting."""
        stream = self.client.receive_messages().__aiter__()
        while True:
            try:
                msg = await (asyncio.wait_for(anext(stream), 30) if self._ended else anext(stream))
            except (StopAsyncIteration, asyncio.TimeoutError):
                self._read()
                return
            self._ended = False
            yield msg

    async def steer(self, prompt: str, taken=None) -> bool:
        if self.client is None or not self.busy or self._stopping:
            return False
        self._waiting.append(prompt)
        self._taken.append(taken)
        try:
            await self.client.query(prompt)
        except Exception:
            i = len(self._waiting) - 1 - self._waiting[::-1].index(prompt)
            self._waiting.pop(i)
            self._taken.pop(i)
            return False
        return True

    async def read_now(self) -> bool:
        # Claude Code takes a waiting message at its next step. Interrupting the step that's running, without the
        # "they pressed Stop" mark, makes it take it at once and carry on from there (checked on a real one, 2026-12-14:
        # read about a second after the interrupt).
        if self.client is None or not self.busy or self._stopping or not self._waiting:
            return False
        await self.client.interrupt()
        return True

    async def interrupt(self) -> None:
        if self.client is not None:
            self._stopping = self.busy
            await self.client.interrupt()

    async def close(self) -> None:
        # Clear/quit may arrive while a background warm-up is still connecting.
        # Finish that connection before disconnecting it, so no CLI is orphaned.
        async with self._connecting:
            client, self.client = self.client, None
            self.busy = False
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass


class ClaudeBrain(Brain):
    name = "claude"

    def __init__(self, model_fn: Callable[[], str] = lambda: "", *, permission_mode="bypassPermissions", can_use_tool=None, mcp_factory=None) -> None:
        self.model_fn = model_fn
        self.unsupported: set[str] = set()  # models the installed Claude Code rejected
        self.permission_mode = permission_mode
        self.can_use_tool = can_use_tool
        self.mcp_factory = mcp_factory
        self.plugins: list[dict] = []
        self.on_rate_limit: Callable[[dict], None] | None = None  # every session's plan usage readings

    def session(self, *, cwd, system, resume=None, model_fn=None, mcp_fn=None, env_fn=None) -> Session:
        return ClaudeSession(self, cwd, system, resume, model_fn, mcp_fn, env_fn)


async def claude_models() -> list[str]:
    """Ask the signed-in runtime when its saved OAuth token cannot list models directly."""
    from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

    await runtimes.ensure("claude")
    async with ClaudeSDKClient(options=ClaudeAgentOptions(setting_sources=[], strict_mcp_config=True)) as client:
        info = await client.get_server_info() or {}
        models = [m.get("resolvedModel") or m.get("value") for m in info.get("models", [])]
        return list(dict.fromkeys(m for m in models if m and m != "default"))
