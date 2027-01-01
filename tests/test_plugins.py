"""Catalog entries can be added independently without changing the engine or settings API."""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import ken_plugins as plugins


class Echo(plugins.Plugin):
    prompt = "Use Echo to repeat a word."
    tools = [{"name": "echo", "inputSchema": {"type": "object"}}]

    async def call(self, name, arguments):
        return {"content": [{"type": "text", "text": arguments["word"]}]}


async def test_optional_plugins_are_independent(monkeypatch):
    load = Mock(return_value=Echo())
    broken = Mock(prompt="", begin=Mock(side_effect=RuntimeError), end=Mock(side_effect=RuntimeError))
    monkeypatch.setattr(plugins, "catalog", lambda: {
        "echo": plugins.Listing("Echo", "Repeat", "Text", "Repeat hi", load),
        "other": plugins.Listing("Other", "Description", "None", "", lambda _: broken),
    })
    state = {"plugin:echo": "invalid"}
    registry = plugins.Plugins(state.get, state.__setitem__)
    registry.connect("http://localhost", "test")
    assert len(registry.view()) == 2 and not registry.servers() and not registry.prompt()
    load.assert_not_called()
    registry.change("other", "default")
    registry.change("echo", "default")
    load.assert_called_once_with("default")
    assert set(registry.servers()) == {"ken_plugin_other", "ken_plugin_echo"} and Echo.prompt in registry.prompt()
    server = registry.installed["echo"]
    msg = {"id": 1, "method": "tools/call", "params": {"name": "echo", "arguments": {"word": "Hi"}}}
    assert (await server.handle(msg))["result"]["isError"]
    registry.begin("Repeat hi", "claude")
    assert not registry.installed["other"].active
    assert (await server.handle(msg))["result"]["content"][0]["text"] == "Hi"
    registry.change("other", None)
    assert list(registry.servers()) == ["ken_plugin_echo"] and server.active
    registry.end()
    assert (await server.handle(msg))["result"]["isError"]


async def test_late_result_is_not_delivered_to_another_reply():
    started, finish = asyncio.Event(), asyncio.Event()

    class Slow(Echo):
        async def call(self, name, arguments):
            started.set()
            await finish.wait()
            return await super().call(name, arguments)

    server = plugins.Installed("echo", "default", Slow(), "http://localhost", "test")
    server.begin("Repeat hi", "codex")
    pending = asyncio.create_task(server.handle({"id": 2, "method": "tools/call",
                                                "params": {"name": "echo", "arguments": {"word": "private"}}}))
    await asyncio.wait_for(started.wait(), 2)
    server.end()
    server.begin("New request", "claude")
    finish.set()
    reply = await pending
    assert reply["result"]["isError"] and "private" not in str(reply)


def test_computer_can_be_disabled(monkeypatch):
    monkeypatch.setattr(plugins, "sys", SimpleNamespace(platform="linux"))
    assert "computer" not in plugins.catalog()
    monkeypatch.setattr(plugins, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setenv("KEN_COMPUTER_USE", "0")
    assert "computer" not in plugins.catalog()


def test_no_computer_listing_without_screen_decoder(monkeypatch):
    monkeypatch.setattr(plugins, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.delenv("KEN_COMPUTER_USE", raising=False)
    monkeypatch.setattr(plugins, "find_spec", lambda name: name != "av")
    assert "computer" not in plugins.catalog()
