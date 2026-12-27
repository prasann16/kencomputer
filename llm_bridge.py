"""Claude Code on other models: a translator between Anthropic's Messages format and OpenAI's chat format.

Ken's brain is Claude Code, which only speaks Anthropic's format. A host's model gateway (AGENT37_LLM_PROXY_URL, with
AGENT37_MANAGED_TOKEN) reaches hundreds of other models but only speaks OpenAI's. With KEN_BRIDGE_MODEL set, Claude Code
is pointed at this computer's own server (web.py /api/llm/v1/messages) and every request is rewritten here on its way
to the gateway, the answer rewritten on its way back: tools, skills and streaming work as they do on Claude.

Opt-in only (for evals and, later, model choice): with either KEN_BRIDGE_MODEL or the gateway's address missing, nothing
here is used. The converters are plain functions (to_openai, from_openai, Stream); `messages` is the web handler."""
from __future__ import annotations

import contextlib
import json
import logging
import os
import uuid
from pathlib import Path

import aiohttp
from aiohttp import web

log = logging.getLogger("ken.llm_bridge")

MAX_BODY = 64 * 1024 * 1024  # a long chat with pictures in it is many MB; past this it isn't a chat
# OpenAI's reason a reply ended → Anthropic's.
STOPS = {"stop": "end_turn", "length": "max_tokens", "tool_calls": "tool_use", "function_call": "tool_use",
         "content_filter": "refusal"}
# The gateway's refusals → Anthropic's error names, so Claude Code shows a plain failure.
ERRORS = {400: "invalid_request_error", 402: "billing_error", 404: "not_found_error", 413: "request_too_large",
          429: "rate_limit_error", 529: "overloaded_error"}


# ------------------------------------------------------------------ opt-in

def model() -> str:
    """The model every request goes to (read each time: a restart can change it)."""
    return os.environ.get("KEN_BRIDGE_MODEL", "").strip()


def gateway() -> str:
    return os.environ.get("AGENT37_LLM_PROXY_URL", "").strip().rstrip("/")


def on() -> bool:
    """Both a model and a gateway are named: Claude Code runs through the bridge."""
    return bool(model() and gateway())


def local_url() -> str:
    """Where Claude Code finds the bridge: Ken's own server on this computer."""
    return f"http://127.0.0.1:{os.environ.get('KEN_WEB_PORT') or '7777'}/api/llm"


def point_claude_code() -> bool:
    """Point Claude Code at the bridge when it's on (its key is Ken's own web token), and take that back when it's off.
    Returns whether the bridge is in use. Off, and never used: nothing is touched."""
    if on():
        from web import load_token  # not at the top: web.py imports the engine
        home = Path(os.environ.get("KEN_HOME", str(Path.home() / ".ken"))).expanduser()
        os.environ["ANTHROPIC_BASE_URL"] = local_url()
        os.environ["ANTHROPIC_AUTH_TOKEN"] = load_token(home)
        return True
    if os.environ.get("ANTHROPIC_BASE_URL") == local_url():
        os.environ.pop("ANTHROPIC_BASE_URL", None)
        os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
    return False


# ------------------------------------------------------------------ the request: Anthropic → OpenAI

def _text(content: object) -> str:
    """A string, or a list of blocks, as one text. A picture or file can't ride in a text: a note says it was there."""
    if isinstance(content, str):
        return content
    parts = []
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text":
            parts.append(str(b.get("text") or ""))
        elif b.get("type") in ("image", "document"):
            parts.append(f"[{b['type']} left out: this model's tools can only return text]")
    return "\n".join(parts)


def _image(block: dict) -> dict | None:
    src = block.get("source") or {}
    if src.get("type") == "base64":
        return {"type": "image_url", "image_url": {"url": f"data:{src.get('media_type', 'image/png')};base64,{src.get('data', '')}"}}
    if src.get("type") == "url":
        return {"type": "image_url", "image_url": {"url": src.get("url", "")}}
    return None


def _user(content: object) -> list[dict]:
    """One user turn. Tool results come first, each its own `tool` message (OpenAI wants them right after the call),
    then whatever the person said or showed as a user message."""
    if isinstance(content, str):
        return [{"role": "user", "content": content}]
    results, parts = [], []
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        kind = b.get("type")
        if kind == "tool_result":
            # Some models refuse an empty tool answer.
            results.append({"role": "tool", "tool_call_id": b.get("tool_use_id", ""), "content": _text(b.get("content")) or "(no output)"})
        elif kind == "text":
            parts.append({"type": "text", "text": str(b.get("text") or "")})
        elif kind == "image" and (img := _image(b)):
            parts.append(img)
        elif kind == "document":
            parts.append({"type": "text", "text": "[document left out: this model can't read it here]"})
    if parts and all(p["type"] == "text" for p in parts):
        return results + [{"role": "user", "content": "\n".join(p["text"] for p in parts)}]  # plain text: every model takes it
    return results + ([{"role": "user", "content": parts}] if parts else [])


def _assistant(content: object) -> list[dict]:
    """One assistant turn: its words and the tools it called. Its thinking is Claude's own and is left out."""
    if isinstance(content, str):
        return [{"role": "assistant", "content": content}] if content else []
    texts, calls = [], []
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text" and b.get("text"):
            texts.append(str(b["text"]))
        elif b.get("type") == "tool_use":
            calls.append({"id": b.get("id", ""), "type": "function",
                          "function": {"name": b.get("name", ""), "arguments": json.dumps(b.get("input") or {})}})
    if not texts and not calls:
        return []  # only thinking: nothing to pass on
    msg: dict = {"role": "assistant", "content": "\n".join(texts) or None}
    if calls:
        msg["tool_calls"] = calls
    return [msg]


def _tools(tools: object) -> list[dict]:
    """Claude Code's own tools. Anthropic's server tools (web_search_… and the like) only exist at Anthropic: skipped."""
    out = []
    for t in tools if isinstance(tools, list) else []:
        if not isinstance(t, dict) or t.get("type") not in (None, "custom") or not t.get("name"):
            continue
        out.append({"type": "function", "function": {"name": t["name"], "description": t.get("description") or "",
                                                     "parameters": t.get("input_schema") or {"type": "object", "properties": {}}}})
    return out


def _tool_choice(choice: object):
    kind = choice.get("type") if isinstance(choice, dict) else None
    if kind == "tool":
        return {"type": "function", "function": {"name": choice.get("name", "")}}
    return {"auto": "auto", "any": "required", "none": "none"}.get(kind)


def to_openai(body: dict, model: str) -> dict:
    """An Anthropic /v1/messages request as an OpenAI chat request for `model`. Built field by field, so anything only
    Anthropic understands (thinking, metadata, betas, cache_control…) never goes upstream."""
    messages = []
    if system := _text(body.get("system")).strip():
        messages.append({"role": "system", "content": system})
    for m in body.get("messages") or []:
        if isinstance(m, dict):
            messages += _assistant(m.get("content")) if m.get("role") == "assistant" else _user(m.get("content"))
    out: dict = {"model": model, "messages": messages}
    if tools := _tools(body.get("tools")):
        out["tools"] = tools
        if (choice := _tool_choice(body.get("tool_choice"))) is not None:
            out["tool_choice"] = choice
    for ours, theirs in (("max_tokens", "max_tokens"), ("temperature", "temperature"), ("top_p", "top_p"), ("stop_sequences", "stop")):
        if body.get(ours) is not None:
            out[theirs] = body[ours]
    if body.get("stream"):
        out["stream"] = True
        out["stream_options"] = {"include_usage": True}  # otherwise a streamed answer never says what it used
    return out


# ------------------------------------------------------------------ the answer: OpenAI → Anthropic

def _id(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:24]


def _input(arguments: object) -> dict:
    """A tool call's arguments as the object Anthropic wants. A model that wrote broken JSON gets an empty one with
    what it wrote under `_raw`, so the tool says what's missing instead of the whole reply failing."""
    if isinstance(arguments, dict):
        return arguments
    if not arguments:
        return {}
    try:
        value = json.loads(arguments)
        return value if isinstance(value, dict) else {"_raw": str(arguments)}
    except (TypeError, ValueError):
        return {"_raw": str(arguments)}


def _usage(usage: object) -> dict:
    usage = usage if isinstance(usage, dict) else {}
    return {"input_tokens": int(usage.get("prompt_tokens") or 0), "output_tokens": int(usage.get("completion_tokens") or 0)}


def _stop(reason: object, called_tools: bool) -> str:
    # Some models call a tool and still say "stop": Claude Code only runs the tool on tool_use.
    return "tool_use" if called_tools else STOPS.get(reason, "end_turn")


def from_openai(resp: dict, model: str) -> dict:
    """A whole (not streamed) OpenAI chat answer as an Anthropic message. `model`: the one Claude Code asked for, which
    is what it expects to hear back."""
    choice = (resp.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    content = []
    if isinstance(msg.get("content"), str) and msg["content"]:
        content.append({"type": "text", "text": msg["content"]})
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        content.append({"type": "tool_use", "id": call.get("id") or _id("toolu_"), "name": fn.get("name", ""),
                        "input": _input(fn.get("arguments"))})
    return {"id": _id("msg_"), "type": "message", "role": "assistant", "model": model, "content": content,
            "stop_reason": _stop(choice.get("finish_reason"), bool(msg.get("tool_calls"))), "stop_sequence": None,
            "usage": _usage(resp.get("usage"))}


class Stream:
    """A streamed OpenAI answer, chunk by chunk, as the events Claude Code expects, in its order: message_start, then
    for each block content_block_start / _delta… / _stop, then message_delta and message_stop. `feed` takes one parsed
    chunk and `finish` ends the message; both return (event name, data) pairs.

    OpenAI sends a tool call in pieces keyed by `index` and never says a block is over; Anthropic has one block open at
    a time, numbered in the order they start. So a new text or tool closes whatever was open. The ending waits for
    `finish`, because what the answer used arrives in a last chunk after the reason it stopped."""

    def __init__(self, model: str) -> None:
        self.model = model
        self.started = self.failed = False
        self.blocks = 0  # how many blocks have been started: the next one's index
        self.open: object = None  # what the open block is: "text", or a tool call's OpenAI index
        self.tools: dict = {}  # OpenAI index → the id of the call there
        self.reason = None
        self.usage = _usage(None)

    def _start(self) -> list:
        if self.started:
            return []
        self.started = True
        msg = {"id": _id("msg_"), "type": "message", "role": "assistant", "model": self.model, "content": [],
               "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 0, "output_tokens": 0}}
        return [("message_start", {"type": "message_start", "message": msg})]

    def _close(self) -> list:
        if self.open is None:
            return []
        self.open = None
        return [("content_block_stop", {"type": "content_block_stop", "index": self.blocks - 1})]

    def _begin(self, what: object, block: dict) -> list:
        out = self._close() + [("content_block_start", {"type": "content_block_start", "index": self.blocks, "content_block": block})]
        self.open, self.blocks = what, self.blocks + 1
        return out

    def _delta(self, delta: dict) -> tuple:
        return ("content_block_delta", {"type": "content_block_delta", "index": self.blocks - 1, "delta": delta})

    def _tool_piece(self, piece: dict) -> list:
        idx, fn = piece.get("index", 0), piece.get("function") or {}
        out = []
        # A new call: an index not seen before, or (some gateways number every call 0) a new id on a seen one.
        if idx not in self.tools or (piece.get("id") and piece["id"] != self.tools[idx]):
            self.tools[idx] = piece.get("id") or _id("toolu_")
            out += self._begin(idx, {"type": "tool_use", "id": self.tools[idx], "name": fn.get("name") or "", "input": {}})
        elif self.open != idx:
            log.warning("a late piece of an already finished tool call was dropped")  # two calls woven together: not seen in practice
            return []
        if fn.get("arguments"):
            out.append(self._delta({"type": "input_json_delta", "partial_json": fn["arguments"]}))
        return out

    def feed(self, chunk: dict) -> list:
        if self.failed or not isinstance(chunk, dict):
            return []
        if chunk.get("error"):  # the model failed partway through
            self.failed = True
            return self._start() + [("error", error_body(_message(chunk), "api_error"))]
        out = self._start()
        if chunk.get("usage"):
            self.usage = _usage(chunk["usage"])
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            # delta.reasoning / reasoning_content (a model's thinking out loud) is left out: it isn't Claude's thinking
            # and Claude Code would refuse it without a signature.
            if isinstance(delta.get("content"), str) and delta["content"]:
                if self.open != "text":
                    out += self._begin("text", {"type": "text", "text": ""})
                out.append(self._delta({"type": "text_delta", "text": delta["content"]}))
            for piece in delta.get("tool_calls") or []:
                out += self._tool_piece(piece)
            if choice.get("finish_reason"):
                self.reason = choice["finish_reason"]
        return out

    def finish(self) -> list:
        """The upstream is done (its [DONE], or it just closed): close what's open and end the message."""
        if self.failed:
            return []
        return self._start() + self._close() + [
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": _stop(self.reason, bool(self.tools)), "stop_sequence": None},
                               "usage": self.usage}),
            ("message_stop", {"type": "message_stop"}),
        ]


class Lines:
    """The `data:` payloads of a server-sent stream, as its bytes arrive (a line can be cut anywhere between reads).
    Comment lines (`: keep-alive`) and anything else are skipped."""

    def __init__(self) -> None:
        self.rest = b""

    def feed(self, data: bytes) -> list[str]:
        *lines, self.rest = (self.rest + data).split(b"\n")
        return [line[5:].strip().decode("utf-8", "replace") for line in lines if line.startswith(b"data:")]


def convert_stream(payloads, model: str) -> list:
    """Every event for a whole stream of `data:` payloads (JSON texts, then "[DONE]"). The handler does the same as
    they arrive; this is the whole thing at once, for tests and for reading."""
    stream, out = Stream(model), []
    for p in payloads:
        if p == "[DONE]":
            break
        try:
            out += stream.feed(json.loads(p))
        except ValueError:
            continue
    return out + stream.finish()


def sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


def count_tokens(body: dict) -> dict:
    """A rough size for Claude Code's "how big is this?" question: about four characters a token."""
    return {"input_tokens": len(json.dumps(body)) // 4}


# ------------------------------------------------------------------ errors

def error_body(message: str, kind: str = "api_error") -> dict:
    return {"type": "error", "error": {"type": kind, "message": message}}


def _error(status: int, message: str, kind: str | None = None) -> web.Response:
    return web.json_response(error_body(message, kind or ERRORS.get(status, "api_error")), status=status)


def _message(payload: object) -> str:
    """What an upstream error says, from its JSON (OpenAI's {"error": {"message"}}) or its bare text."""
    if isinstance(payload, dict):
        err = payload.get("error")
        return str((err.get("message") if isinstance(err, dict) else err) or payload.get("message") or payload)[:1000]
    return str(payload)[:1000]


def upstream_error(status: int, text: str) -> web.Response:
    """The gateway said no, as Anthropic would say it, with a status that means the same."""
    try:
        said = _message(json.loads(text))
    except ValueError:
        said = text.strip()[:1000]
    if status in (401, 403):
        # The gateway refused Ken's own key (it changes on restarts): not the person's Claude sign-in, which a 401
        # would make Ken doubt (engine.explain_failure). A plain 400 fails once, with no retries.
        return _error(400, f"The model service refused Ken's access ({status}). {said}", "invalid_request_error")
    return _error(status if status in ERRORS or status >= 500 else 400, said or f"The model service answered {status}.")


# ------------------------------------------------------------------ the web handlers (web.py routes them)

async def _body(request: web.Request) -> dict:
    # Read straight off the connection: the server's usual size limit is far below a long chat with pictures.
    raw = await request.content.read(MAX_BODY + 1)
    while len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise web.HTTPRequestEntityTooLarge(max_size=MAX_BODY, actual_size=len(raw))
    body = json.loads(raw)
    if not isinstance(body, dict):
        raise ValueError("not an object")
    return body


async def count(request: web.Request) -> web.Response:
    """POST /api/llm/v1/messages/count_tokens."""
    try:
        return web.json_response(count_tokens(await _body(request)))
    except ValueError:
        return _error(400, "The request isn't JSON.")


async def _stream_back(request: web.Request, up, asked: str) -> web.StreamResponse:
    """The gateway's stream, sent on as Anthropic's events as it arrives."""
    out = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
    await out.prepare(request)
    lines, stream, done = Lines(), Stream(asked), False
    try:
        async for data in up.content.iter_any():
            for payload in lines.feed(data):
                if payload == "[DONE]":
                    done = True
                    continue
                try:
                    events = [] if done else stream.feed(json.loads(payload))
                except ValueError:
                    continue
                for event in events:
                    await out.write(sse(*event))
        for event in stream.finish():  # also when the gateway closed without its [DONE]
            await out.write(sse(*event))
        await out.write_eof()
    except (aiohttp.ClientError, TimeoutError, ConnectionError) as e:
        # Too late for a status: the answer has begun. Say so in the stream (if Claude Code is still there).
        log.warning("the model stream broke off: %s", e)
        with contextlib.suppress(Exception):
            await out.write(sse("error", error_body("The model service stopped answering partway through.")))
    return out


async def messages(request: web.Request) -> web.StreamResponse:
    """POST /api/llm/v1/messages: Claude Code's request, sent to the gateway as an OpenAI one, and the answer (whole or
    streamed) sent back as Anthropic's. The model, the gateway and its key are read now, not at start-up: the key
    changes when the computer restarts."""
    name, url, token = model(), gateway(), os.environ.get("AGENT37_MANAGED_TOKEN", "").strip()
    if not name or not url:
        return _error(503, "No other model is set up on this computer (KEN_BRIDGE_MODEL and a model gateway).")
    try:
        body = await _body(request)
    except ValueError:
        return _error(400, "The request isn't JSON.")
    asked = str(body.get("model") or name)
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}  # only these: Claude Code's own headers stay here
    # No limit on the whole answer (a long one streams for minutes), but a gateway gone quiet must not hang the reply.
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=300)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.post(f"{url}/chat/completions", json=to_openai(body, name), headers=headers) as up:
                if up.status >= 400:
                    return upstream_error(up.status, await up.text(errors="replace"))
                if body.get("stream") and "text/event-stream" in up.headers.get("Content-Type", ""):
                    return await _stream_back(request, up, asked)
                answer = json.loads(await up.text(errors="replace"))
                if not isinstance(answer, dict) or answer.get("error") or not answer.get("choices"):
                    return _error(502, _message(answer))  # a 200 that is really an error
                if body.get("stream"):
                    return _error(502, "The model service didn't stream its answer.")
                return web.json_response(from_openai(answer, asked))
    except (aiohttp.ClientError, TimeoutError, ValueError) as e:
        log.warning("the model gateway couldn't be reached or read: %s", e)
        return _error(502, "The model service couldn't be reached.")
