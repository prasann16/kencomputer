"""Optional, bundled tools for Ken's main conversation. The catalog is trusted code.
Settings can select an entry and one of its declared options, never a module, URL or command.
"""
from __future__ import annotations

import logging
import os
import secrets
import sys
from dataclasses import dataclass
from importlib.util import find_spec
from typing import Callable

log = logging.getLogger("ken")


class Plugin:
    """One local MCP server. Only a direct request in the main chat opens a turn."""

    prompt = ""
    tools = []

    def begin(self, request: str, backend: str):
        pass

    def end(self):
        """Revoke outstanding work immediately. May be called more than once."""

    async def call(self, name: str, arguments: dict) -> dict:
        raise NotImplementedError


@dataclass(frozen=True)
class Listing:
    title: str
    description: str
    access: str
    example: str
    load: Callable[[str], Plugin]
    icon: str = "M4 4h16v16H4zM12 4v16M4 12h16"
    options: tuple = ()  # (id, label, setup instructions), first is the default
    link: tuple = ()  # optional (label, URL)


def _computer(option):
    from computer import Computer
    return Computer(option)


def catalog():
    entries = {}
    if (sys.platform == "darwin" and os.environ.get("KEN_COMPUTER_USE") != "0"
            and find_spec("av") and find_spec("numpy")):
        entries["computer"] = Listing(
            title="Computer Use", load=_computer,
            icon="M3 4h18v13H3zM12 17v4M7 21h10M9 8l6 3-3 1-1 3z",
            description="Let Ken work in Mac apps by clicking, scrolling and typing.",
            access="Approve access on this Mac for each reply, up to 15 minutes. Stop the reply to end access. "
                   "Your selected AI receives screenshots and may keep them in chat history after removal.",
            example="Use my Mac to start a new note in Notes.",
            options=(
                ("builtin", "Built-in", "Ken sees your main display. Allow Accessibility and Screen Recording "
                 "when prompted. Leave the pointer in the top-left corner to stop."),
                ("freefall", "Freefall", "Open Freefall and choose Background or Drive. Its shared screen, safety "
                 "checks and configured services apply. Press Esc twice in Freefall to interrupt it."),
            ),
            link=("Get Freefall", "https://github.com/walidboulanouar/freefall"),
        )
    return entries


class Installed:
    """Each install has its own credential. Old sessions lose access even after a reinstall."""

    def __init__(self, name, option, plugin, base, token):
        self.name, self.option, self.plugin = name, option, plugin
        self.key = secrets.token_urlsafe(32)
        self.config = {"type": "http", "url": f"{base}/mcp/plugins/{name}", "timeout": 120_000,
                       "headers": {"Authorization": f"Bearer {token}", "X-Ken-Plugin": self.key}}
        self.active = None

    def begin(self, request, backend):
        try:
            self.plugin.begin(request, backend)
            self.active = object()  # distinguish this reply from a later one
        except Exception:
            self.end()
            log.exception("Couldn't start plugin %s", self.name)

    def end(self):
        self.active = None
        try:
            self.plugin.end()
        except Exception:
            log.exception("Couldn't stop plugin %s", self.name)

    async def handle(self, msg):
        if not isinstance(msg, dict) or "id" not in msg:
            return None
        reply = {"jsonrpc": "2.0", "id": msg["id"]}
        method, params = msg.get("method"), msg.get("params") or {}
        if not isinstance(params, dict):
            return {**reply, "error": {"code": -32602, "message": "Invalid parameters"}}
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                      "serverInfo": {"name": self.name, "version": "1"}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": self.plugin.tools}
        elif method == "tools/call":
            args, name, turn = params.get("arguments", {}), params.get("name"), self.active
            if not turn:
                result = {"isError": True, "content": [{"type": "text", "text": "Requires a direct request to Ken."}]}
            elif not isinstance(args, dict) or name not in [t["name"] for t in self.plugin.tools]:
                return {**reply, "error": {"code": -32602, "message": "Invalid tool or arguments"}}
            else:
                result = await self.plugin.call(name, args)
                if self.active is not turn:
                    result = {"isError": True, "content": [{"type": "text", "text": "Plugin access ended."}]}
        else:
            return {**reply, "error": {"code": -32601, "message": "Unknown method"}}
        return {**reply, "result": result}


class Plugins:
    def __init__(self, read, write):
        self.read, self.write = read, write
        self.version = 0
        self.entries: dict[str, Listing] = {}
        self.installed: dict[str, Installed] = {}

    def connect(self, base, token):
        """Called only for Ken's own loopback server. A missing or invalid preference grants nothing."""
        self.end()
        self.installed.clear()
        self.version += 1
        self.base, self.token = base, token
        self.entries = catalog()
        for name in self.entries:
            if option := self.read("plugin:" + name):
                try:
                    self.installed[name] = self._load(name, option)
                except Exception:
                    log.exception("Couldn't load plugin %s", name)

    def view(self):
        return [{"id": name, "title": item.title, "description": item.description, "icon": item.icon,
                 "access": item.access, "example": item.example, "options": item.options, "link": item.link,
                 "installed": self.installed[name].option if name in self.installed else None}
                for name, item in self.entries.items()]

    def _load(self, name, option):
        item = self.entries[name]
        if option not in ([o[0] for o in item.options] or ["default"]):
            raise ValueError("Choose an available plugin option.")
        return Installed(name, option, item.load(option), self.base, self.token)

    def change(self, name, option):
        if name not in self.entries:
            raise KeyError(name)
        new = self._load(name, option) if option is not None else None
        # Fail closed even if saving the new preference fails.
        self.version += 1
        if old := self.installed.pop(name, None):
            old.end()
        self.write("plugin:" + name, option or "")
        if new:
            self.installed[name] = new

    def begin(self, request, backend):
        for server in self.installed.values():
            server.begin(request, backend)

    def end(self):
        for server in self.installed.values():
            server.end()

    def prompt(self):
        return "".join("\n\n" + s.plugin.prompt for s in self.installed.values() if s.plugin.prompt)

    def servers(self):
        # Keep the user's own MCP servers (e.g. "computer") independent of catalog names.
        return {"ken_plugin_" + name: s.config for name, s in self.installed.items()}
