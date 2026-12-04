"""Claude Code on other models (llm_bridge.py): Anthropic's Messages format turned into OpenAI's chat format and back,
whole and streamed, through Ken's own web route, and only when KEN_BRIDGE_MODEL and a model gateway are both set."""
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest
from aiohttp import web

os.environ["KEN_HOME"] = tempfile.mkdtemp()  # never a live Ken (see conftest.py)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import llm_bridge  # noqa: E402
import onboarding  # noqa: E402
from llm_bridge import Lines, convert_stream, count_tokens, from_openai, to_openai  # noqa: E402
from test_hosted import engine  # noqa: E402,F401
from web import WebApp  # noqa: E402

MODEL = "deepseek/deepseek-v4.1-flash"
AI_VARS = ("KEN_BRIDGE_MODEL", "AGENT37_LLM_PROXY_URL", "AGENT37_MANAGED_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN",
           "KEN_INCLUDED_AI_URL", "KEN_INCLUDED_AI_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "KEN_USE_CREDITS",
           "KEN_CREDITS_FOR_NOW", "KEN_WEB_PORT", "KEN_WEB_TOKEN")


@pytest.fixture(autouse=True)
def clean_env():
    """Each test starts with no AI set up, and leaves the settings as it found them (the code under test writes them)."""
    before = {name: os.environ.pop(name, None) for name in AI_VARS}
    yield
    for name, value in before.items():
        os.environ.pop(name, None)
        if value is not None:
            os.environ[name] = value


# ------------------------------------------------------------------ the request

def test_a_plain_request_becomes_a_chat_request():
    out = to_openai({"model": "claude-x", "system": "Be Ken.", "max_tokens": 100, "temperature": 0.2, "top_p": 0.9,
                     "stop_sequences": ["END"], "metadata": {"user_id": "u"}, "thinking": {"type": "enabled"}, "betas": ["x"],
                     "messages": [{"role": "user", "content": "hi"}]}, MODEL)
    assert out == {"model": MODEL, "messages": [{"role": "system", "content": "Be Ken."}, {"role": "user", "content": "hi"}],
                   "max_tokens": 100, "temperature": 0.2, "top_p": 0.9, "stop": ["END"]}


def test_a_system_list_is_one_system_message_without_cache_marks():
    out = to_openai({"system": [{"type": "text", "text": "One.", "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": "Two."}],
                     "messages": [{"role": "user", "content": [{"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}}]}]}, MODEL)
    assert out["messages"] == [{"role": "system", "content": "One.\nTwo."}, {"role": "user", "content": "hi"}]
    assert "cache_control" not in json.dumps(out)


def test_streaming_asks_for_usage():
    out = to_openai({"stream": True, "messages": []}, MODEL)
    assert out["stream"] is True and out["stream_options"] == {"include_usage": True}


def test_pictures_become_image_urls():
    out = to_openai({"messages": [{"role": "user", "content": [
        {"type": "text", "text": "what is this?"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}},
        {"type": "image", "source": {"type": "url", "url": "https://x.example/a.png"}}]}]}, MODEL)
    assert out["messages"][0]["content"] == [
        {"type": "text", "text": "what is this?"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}},
        {"type": "image_url", "image_url": {"url": "https://x.example/a.png"}}]


def test_tool_calls_and_their_results_go_round():
    """What the assistant called comes back as tool_calls; each result is its own tool message, before the words."""
    out = to_openai({"messages": [
        {"role": "user", "content": "list and read"},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "hmm", "signature": "s"}, {"type": "redacted_thinking", "data": "x"},
            {"type": "text", "text": "On it."},
            {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "ls"}},
            {"type": "tool_use", "id": "toolu_2", "name": "Read", "input": {"file_path": "/a"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": "a\nb"},
            {"type": "tool_result", "tool_use_id": "toolu_2", "is_error": True, "content": [
                {"type": "text", "text": "a picture:"}, {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QQ=="}}]},
            {"type": "text", "text": "and then stop"}]}]}, MODEL)
    assert out["messages"][1] == {"role": "assistant", "content": "On it.", "tool_calls": [
        {"id": "toolu_1", "type": "function", "function": {"name": "Bash", "arguments": '{"command": "ls"}'}},
        {"id": "toolu_2", "type": "function", "function": {"name": "Read", "arguments": '{"file_path": "/a"}'}}]}
    assert out["messages"][2] == {"role": "tool", "tool_call_id": "toolu_1", "content": "a\nb"}
    assert out["messages"][3]["role"] == "tool" and out["messages"][3]["tool_call_id"] == "toolu_2"
    assert out["messages"][3]["content"].startswith("a picture:\n[image left out")
    assert out["messages"][4] == {"role": "user", "content": "and then stop"}
    assert "thinking" not in json.dumps(out) and "QQ==" not in json.dumps(out)


def test_thinking_alone_is_no_message_and_an_empty_result_still_says_something():
    out = to_openai({"messages": [
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "hmm", "signature": "s"}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "Bash", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": ""}]}]}, MODEL)
    assert [m["role"] for m in out["messages"]] == ["assistant", "tool"]
    assert out["messages"][0]["content"] is None and out["messages"][1]["content"] == "(no output)"


def test_tools_and_tool_choice():
    body = {"messages": [], "tools": [
        {"name": "Bash", "description": "Run it.", "input_schema": {"type": "object", "properties": {"command": {"type": "string"}}},
         "cache_control": {"type": "ephemeral"}},
        {"type": "custom", "name": "Read", "input_schema": {"type": "object"}},
        {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]}
    out = to_openai(body, MODEL)
    assert out["tools"] == [
        {"type": "function", "function": {"name": "Bash", "description": "Run it.",
                                          "parameters": {"type": "object", "properties": {"command": {"type": "string"}}}}},
        {"type": "function", "function": {"name": "Read", "description": "", "parameters": {"type": "object"}}}]
    assert "tool_choice" not in out
    choice = lambda c: to_openai({**body, "tool_choice": c}, MODEL)["tool_choice"]  # noqa: E731
    assert choice({"type": "auto"}) == "auto" and choice({"type": "any"}) == "required" and choice({"type": "none"}) == "none"
    assert choice({"type": "tool", "name": "Bash"}) == {"type": "function", "function": {"name": "Bash"}}
    assert "tool_choice" not in to_openai({"messages": [], "tool_choice": {"type": "auto"}}, MODEL)  # no tools: nothing to choose


# ------------------------------------------------------------------ the whole answer

def test_a_whole_answer_becomes_a_message():
    out = from_openai({"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Hello.", "reasoning": "hmm"}}],
                       "usage": {"prompt_tokens": 12, "completion_tokens": 3}}, "claude-x")
    assert out["id"].startswith("msg_") and out["type"] == "message" and out["role"] == "assistant" and out["model"] == "claude-x"
    assert out["content"] == [{"type": "text", "text": "Hello."}]
    assert out["stop_reason"] == "end_turn" and out["usage"] == {"input_tokens": 12, "output_tokens": 3}


def test_a_whole_answer_with_tool_calls_and_bad_json():
    out = from_openai({"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "Bash", "arguments": '{"command": "ls"}'}},
        {"id": "call_2", "type": "function", "function": {"name": "Read", "arguments": '{"file_path": '}},
        {"id": "call_3", "type": "function", "function": {"name": "Now", "arguments": ""}}]}}]}, "claude-x")
    assert out["content"] == [
        {"type": "tool_use", "id": "call_1", "name": "Bash", "input": {"command": "ls"}},
        {"type": "tool_use", "id": "call_2", "name": "Read", "input": {"_raw": '{"file_path": '}},
        {"type": "tool_use", "id": "call_3", "name": "Now", "input": {}}]
    assert out["stop_reason"] == "tool_use"


def test_why_it_stopped():
    stop = lambda r: from_openai({"choices": [{"finish_reason": r, "message": {"content": "x"}}]}, "m")["stop_reason"]  # noqa: E731
    assert [stop("stop"), stop("length"), stop("content_filter"), stop(None)] == ["end_turn", "max_tokens", "refusal", "end_turn"]


def test_count_tokens_is_a_rough_size():
    body = {"messages": [{"role": "user", "content": "x" * 4000}]}
    assert count_tokens(body) == {"input_tokens": len(json.dumps(body)) // 4} and count_tokens(body)["input_tokens"] >= 1000


# ------------------------------------------------------------------ the streamed answer

def chunk(delta=None, finish=None, **more):
    return json.dumps({"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}], **more})


def tool(index, id=None, name=None, args=None):
    fn = {k: v for k, v in (("name", name), ("arguments", args)) if v is not None}
    return {"tool_calls": [{"index": index, **({"id": id, "type": "function"} if id else {}), "function": fn}]}


USAGE = json.dumps({"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 7}})


def names(events):
    return [name for name, _ in events]


def test_streamed_text():
    events = convert_stream([chunk({"role": "assistant", "content": ""}), chunk({"content": "Hel"}), chunk({"content": "lo"}),
                             chunk(finish="stop"), USAGE, "[DONE]"], "claude-x")
    assert names(events) == ["message_start", "content_block_start", "content_block_delta", "content_block_delta",
                             "content_block_stop", "message_delta", "message_stop"]
    start = events[0][1]["message"]
    assert start["id"].startswith("msg_") and start["model"] == "claude-x" and start["usage"]["input_tokens"] == 0
    assert events[1][1] == {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}
    assert [e[1]["delta"] for e in events[2:4]] == [{"type": "text_delta", "text": "Hel"}, {"type": "text_delta", "text": "lo"}]
    assert events[5][1] == {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                            "usage": {"input_tokens": 20, "output_tokens": 7}}
    assert all(data["type"] == name for name, data in events)


def test_a_streamed_tool_call_split_over_several_chunks():
    events = convert_stream([chunk(tool(0, "call_1", "Bash", "")), chunk(tool(0, args='{"comm')), chunk(tool(0, args='and": "ls"}')),
                             chunk(finish="tool_calls"), "[DONE]"], "m")
    assert names(events) == ["message_start", "content_block_start", "content_block_delta", "content_block_delta",
                             "content_block_stop", "message_delta", "message_stop"]
    assert events[1][1]["content_block"] == {"type": "tool_use", "id": "call_1", "name": "Bash", "input": {}}
    pieces = [e[1]["delta"] for e in events[2:4]]
    assert all(p["type"] == "input_json_delta" for p in pieces)
    assert json.loads("".join(p["partial_json"] for p in pieces)) == {"command": "ls"}
    assert events[5][1]["delta"]["stop_reason"] == "tool_use"


def test_two_streamed_tool_calls_each_get_their_own_block():
    events = convert_stream([chunk(tool(0, "call_1", "Bash", '{"command":')), chunk(tool(0, args=' "ls"}')),
                             chunk(tool(1, "call_2", "Read", '{"file_path": "/a"}')), chunk(finish="stop")], "m")  # no [DONE]
    assert names(events) == ["message_start", "content_block_start", "content_block_delta", "content_block_delta", "content_block_stop",
                             "content_block_start", "content_block_delta", "content_block_stop", "message_delta", "message_stop"]
    assert [e[1]["index"] for e in events[1:8]] == [0, 0, 0, 0, 1, 1, 1]
    assert events[5][1]["content_block"]["id"] == "call_2" and events[5][1]["content_block"]["name"] == "Read"
    assert events[8][1]["delta"]["stop_reason"] == "tool_use"  # it called tools, whatever it said


def test_two_tool_calls_both_numbered_zero_are_told_apart_by_id():
    events = convert_stream([chunk(tool(0, "call_1", "Bash", "{}")), chunk(tool(0, "call_2", "Read", "{}")), "[DONE]"], "m")
    assert [e[1]["content_block"]["id"] for e in events if e[0] == "content_block_start"] == ["call_1", "call_2"]


def test_streamed_text_then_a_tool_call_then_text_again():
    events = convert_stream([chunk({"content": "Looking.", "reasoning_content": "should I?"}), chunk({"reasoning": "yes"}),
                             chunk(tool(0, "call_1", "Bash", "{}")), chunk({"content": "Done."}), chunk(finish="tool_calls"), "[DONE]"], "m")
    assert names(events) == ["message_start", "content_block_start", "content_block_delta", "content_block_stop",
                             "content_block_start", "content_block_delta", "content_block_stop",
                             "content_block_start", "content_block_delta", "content_block_stop", "message_delta", "message_stop"]
    assert [e[1]["content_block"]["type"] for e in events if e[0] == "content_block_start"] == ["text", "tool_use", "text"]
    assert [e[1]["index"] for e in events if e[0] == "content_block_stop"] == [0, 1, 2]
    assert "should I?" not in json.dumps(events) and "yes" not in json.dumps([e[1].get("delta") for e in events])


def test_an_empty_stream_still_ends_properly_and_a_broken_one_says_so():
    assert names(convert_stream(["[DONE]"], "m")) == ["message_start", "message_delta", "message_stop"]
    events = convert_stream([chunk({"content": "He"}), json.dumps({"error": {"message": "model fell over", "code": 502}}), "[DONE]"], "m")
    assert names(events)[-1] == "error"
    assert events[-1][1] == {"type": "error", "error": {"type": "api_error", "message": "model fell over"}}


def test_stream_lines_cut_anywhere_come_out_whole():
    lines = Lines()
    assert lines.feed(b': keep-alive\n\ndata: {"a"') == []
    assert lines.feed(b': 1}\n\ndata: [DO') == ['{"a": 1}']
    assert lines.feed(b"NE]\r\n\r\n") == ["[DONE]"]


# ------------------------------------------------------------------ through the real web route, to a fake gateway

async def gateway(aiohttp_server, monkeypatch, answer):
    """A stand-in for the host's model gateway: remembers what it was sent, answers with `answer(request)`."""
    seen = []

    async def chat(request):
        seen.append({"auth": request.headers.get("Authorization"), "key": request.headers.get("x-api-key"), "body": await request.json()})
        return await answer(request)

    app = web.Application()
    app.router.add_post("/llm/v1/chat/completions", chat)
    server = await aiohttp_server(app)
    monkeypatch.setenv("AGENT37_LLM_PROXY_URL", f"http://127.0.0.1:{server.port}/llm/v1/")
    monkeypatch.setenv("AGENT37_MANAGED_TOKEN", "managed-token")
    monkeypatch.setenv("KEN_BRIDGE_MODEL", MODEL)
    return seen


async def ken(engine, aiohttp_client):  # noqa: F811
    app = WebApp(engine, engine.home)
    return app, await aiohttp_client(app.build())


ASK = {"model": "claude-sonnet-4-5", "max_tokens": 50, "system": [{"type": "text", "text": "Be Ken."}],
       "messages": [{"role": "user", "content": "hi"}],
       "tools": [{"name": "Bash", "description": "Run it.", "input_schema": {"type": "object"}}]}


async def test_a_whole_answer_through_the_web_route(engine, aiohttp_client, aiohttp_server, monkeypatch):  # noqa: F811
    async def answer(request):
        return web.json_response({"choices": [{"finish_reason": "tool_calls", "message": {"content": "Sure.", "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "Bash", "arguments": '{"command": "ls"}'}}]}}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 4}})

    seen = await gateway(aiohttp_server, monkeypatch, answer)
    app, client = await ken(engine, aiohttp_client)
    assert (await client.post("/api/llm/v1/messages", json=ASK)).status == 401  # no key: not let in
    assert (await client.post("/api/llm/v1/messages", json=ASK, headers={"x-api-key": "wrong"})).status == 401
    assert (await client.post("/api/meta", headers={"x-api-key": app.token})).status == 401  # x-api-key opens the bridge only
    assert seen == []
    r = await client.post("/api/llm/v1/messages?beta=true", json=ASK, headers={"x-api-key": app.token, "anthropic-version": "2023-06-01"})
    assert r.status == 200
    msg = await r.json()
    assert msg["type"] == "message" and msg["model"] == "claude-sonnet-4-5" and msg["stop_reason"] == "tool_use"
    assert msg["content"] == [{"type": "text", "text": "Sure."}, {"type": "tool_use", "id": "call_1", "name": "Bash", "input": {"command": "ls"}}]
    assert msg["usage"] == {"input_tokens": 9, "output_tokens": 4}
    # The gateway got an OpenAI request for the bridge's model, with the gateway's key and not Ken's.
    assert seen[0]["auth"] == "Bearer managed-token" and seen[0]["key"] is None
    assert seen[0]["body"]["model"] == MODEL and seen[0]["body"]["messages"][0] == {"role": "system", "content": "Be Ken."}
    assert seen[0]["body"]["tools"][0]["function"]["name"] == "Bash" and "stream" not in seen[0]["body"]
    assert (await client.post("/api/llm/v1/messages", json=ASK, headers={"Authorization": f"Bearer {app.token}"})).status == 200


async def test_a_streamed_answer_through_the_web_route(engine, aiohttp_client, aiohttp_server, monkeypatch):  # noqa: F811
    async def answer(request):
        out = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await out.prepare(request)
        text = "".join(f"data: {p}\n\n" for p in (chunk({"content": "Hi "}), chunk({"content": "there."}), chunk(tool(0, "call_1", "Bash", '{"command"')),
                                                    chunk(tool(0, args=': "ls"}')), chunk(finish="tool_calls"), USAGE, "[DONE]")).encode()
        for i in range(0, len(text), 37):  # in awkward pieces, as a network would
            await out.write(text[i:i + 37])
        return out

    seen = await gateway(aiohttp_server, monkeypatch, answer)
    app, client = await ken(engine, aiohttp_client)
    r = await client.post("/api/llm/v1/messages", json={**ASK, "stream": True}, headers={"x-api-key": app.token})
    assert r.status == 200 and r.headers["Content-Type"].startswith("text/event-stream")
    blocks = [b for b in (await r.text()).split("\n\n") if b]
    events = [(b.split("\n")[0].removeprefix("event: "), json.loads(b.split("\n")[1].removeprefix("data: "))) for b in blocks]
    assert names(events) == ["message_start", "content_block_start", "content_block_delta", "content_block_delta", "content_block_stop",
                             "content_block_start", "content_block_delta", "content_block_delta", "content_block_stop",
                             "message_delta", "message_stop"]
    assert "".join(e[1]["delta"].get("text", "") for e in events if e[0] == "content_block_delta") == "Hi there."
    assert json.loads("".join(e[1]["delta"].get("partial_json", "") for e in events if e[0] == "content_block_delta")) == {"command": "ls"}
    assert events[-2][1]["delta"]["stop_reason"] == "tool_use" and events[-2][1]["usage"] == {"input_tokens": 20, "output_tokens": 7}
    assert seen[0]["body"]["stream"] is True and seen[0]["body"]["stream_options"] == {"include_usage": True}


async def test_the_gateway_saying_no_is_a_plain_anthropic_error(engine, aiohttp_client, aiohttp_server, monkeypatch):  # noqa: F811
    status = {"now": 402}

    async def answer(request):
        return web.json_response({"error": {"message": "budget exhausted", "code": status["now"]}}, status=status["now"])

    await gateway(aiohttp_server, monkeypatch, answer)
    app, client = await ken(engine, aiohttp_client)
    key = {"x-api-key": app.token}
    for ask in (ASK, {**ASK, "stream": True}):
        r = await client.post("/api/llm/v1/messages", json=ask, headers=key)
        assert r.status == 402 and await r.json() == {"type": "error", "error": {"type": "billing_error", "message": "budget exhausted"}}
    for theirs, ours, kind in ((429, 429, "rate_limit_error"), (500, 500, "api_error"), (404, 404, "not_found_error"),
                               (401, 400, "invalid_request_error")):  # the gateway's key refused is not their Claude's
        status["now"] = theirs
        r = await client.post("/api/llm/v1/messages", json=ASK, headers=key)
        assert r.status == ours and (await r.json())["error"]["type"] == kind
    monkeypatch.setenv("AGENT37_LLM_PROXY_URL", "http://127.0.0.1:9/llm/v1")  # nothing there
    r = await client.post("/api/llm/v1/messages", json=ASK, headers=key)
    assert r.status == 502 and (await r.json())["type"] == "error"


async def test_with_no_model_named_the_route_says_so_and_counting_still_works(engine, aiohttp_client):  # noqa: F811
    app, client = await ken(engine, aiohttp_client)
    r = await client.post("/api/llm/v1/messages", json=ASK, headers={"x-api-key": app.token})
    assert r.status == 503 and (await r.json())["type"] == "error"
    r = await client.post("/api/llm/v1/messages/count_tokens", json=ASK, headers={"x-api-key": app.token})
    assert r.status == 200 and await r.json() == {"input_tokens": len(json.dumps(ASK)) // 4}
    assert (await client.post("/api/llm/v1/messages/count_tokens", json=ASK)).status == 401


# ------------------------------------------------------------------ opt-in: which AI Claude Code is pointed at

def included(monkeypatch):
    monkeypatch.setenv("KEN_INCLUDED_AI_URL", "https://ai.example/")
    monkeypatch.setenv("KEN_INCLUDED_AI_TOKEN", "included-key")


def wiring():
    return os.environ.get("ANTHROPIC_BASE_URL"), os.environ.get("ANTHROPIC_AUTH_TOKEN")


@pytest.mark.parametrize("name, value", [("KEN_BRIDGE_MODEL", MODEL), ("AGENT37_LLM_PROXY_URL", "https://api.agent37.com/llm/v1"), (None, None)])
def test_without_both_settings_nothing_changes(monkeypatch, name, value):
    """Only one of the two (or neither): Ken's AI wiring is exactly what it was."""
    if name:
        monkeypatch.setenv(name, value)
    assert not llm_bridge.on()
    assert not onboarding.use_included_ai() and wiring() == (None, None)  # nothing connected: nothing set
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "their-own")
    included(monkeypatch)
    assert not onboarding.use_included_ai() and wiring() == (None, None)  # their own Claude comes first, as ever
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN")
    assert onboarding.use_included_ai() and wiring() == ("https://ai.example", "included-key")  # the included AI, as ever


def test_bot_points_claude_code_as_before_when_no_model_is_named(monkeypatch):
    import bot
    assert not llm_bridge.on()
    included(monkeypatch)
    assert bot.use_included_ai() and wiring() == ("https://ai.example", "included-key")
    assert onboarding.included_ai_in_use()


def test_with_both_settings_claude_code_goes_through_the_bridge_and_stays_there(monkeypatch):
    from web import load_token
    included(monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "their-own")
    monkeypatch.setenv("KEN_BRIDGE_MODEL", MODEL)
    monkeypatch.setenv("AGENT37_LLM_PROXY_URL", "https://api.agent37.com/llm/v1")
    monkeypatch.setenv("KEN_WEB_PORT", "7801")
    token = load_token(Path(os.environ["KEN_HOME"]))
    for _ in range(2):  # it runs again on every status check: still the bridge, not the included AI
        assert not onboarding.use_included_ai()
        assert wiring() == ("http://127.0.0.1:7801/api/llm", token)
    assert not onboarding.included_ai_in_use()
    monkeypatch.delenv("KEN_BRIDGE_MODEL")  # switched off: back to what it would have been
    assert not onboarding.use_included_ai() and wiring() == (None, None)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN")
    assert onboarding.use_included_ai() and wiring() == ("https://ai.example", "included-key")
