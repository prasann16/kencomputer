"""Freefall 0.6's local app bridge (src/freefall/mcp/Bridge and server/Hub.control).

Use the same authenticated channel as 'freefall mcp', without its fallback to a
second screen capturer when the app is offline. Ken plans, Freefall gates and
executes a single command. Never select a mode or launch a Freefall task.
"""
from __future__ import annotations

import base64
import io
import json
import os
import socket
import time
from pathlib import Path

OFFLINE = "Open Freefall and connect one app to its local brain, then ask Ken again."
LIMIT = 16 << 20


def _command(kind, value):
    if kind == "type":
        return "type " + json.dumps(value, ensure_ascii=False)
    if kind == "key":
        # Freefall calls the Mac backspace key "delete". Ken's delete goes forward.
        mods, sep, key = value.rpartition("+")
        return "press " + mods + sep + ("forwarddelete" if key == "delete" else key)
    x, y, lines = value
    if kind == "scroll":
        return f"scroll {x} {y} 0 {lines * 40}"  # Freefall uses screenshot pixels, positive down
    if kind == "right_click":
        return f"click {x} {y} right"
    return f"{'double' if kind == 'double_click' else kind} {x} {y}"


class Freefall:
    def __init__(self):
        port = os.environ.get("FREEFALL_PORT", "8765")
        if not (port.isascii() and port.isdigit() and len(port) <= 5):
            port = "8765"
        self.sock = Path.home() / ".freefall" / f"control-{port}.sock"
        self.token = None
        self.mode = None
        self.sequence = -1

    def _request(self, op, check, **args):
        pending = False
        try:
            if not self.token:
                token = self.sock.with_suffix(".token").read_text().strip()
                if len(token) < 32 or not token.isascii() or not token.isalnum():
                    raise PermissionError(OFFLINE)
                self.token = token
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(2)
                conn.connect(str(self.sock))
                check()
                pending = op == "act"
                conn.sendall(json.dumps(dict(op=op, token=self.token, **args)).encode() + b"\n")
                conn.settimeout(0.2)
                deadline = time.monotonic() + (40 if op == "act" else 10)
                data = bytearray()
                while not data.endswith(b"\n"):
                    check()
                    if time.monotonic() >= deadline or len(data) >= LIMIT:
                        raise TimeoutError
                    try:
                        chunk = conn.recv(65536)
                    except socket.timeout:
                        continue
                    if not chunk:
                        raise ConnectionError
                    data.extend(chunk)
                reply = json.loads(data)
                pending = False
            if reply.get("offline"):
                raise PermissionError(OFFLINE)
            if "value" not in reply:
                raise PermissionError("Freefall refused this request. Check the Freefall app. Do not retry.")
            return reply["value"]
        except PermissionError:
            raise
        except (OSError, ValueError):
            if pending:
                raise PermissionError("Freefall disconnected. Input may have been sent. Do not repeat it.") from None
            raise PermissionError(OFFLINE) from None
        finally:
            if pending:
                # Closing the connection doesn't cancel an outstanding confirmation. A refusal
                # or a busy response, on the other hand, must never stop someone else's work.
                try:
                    self._request("stop", lambda: None)
                except PermissionError:
                    pass

    def observe(self, check):
        import av

        view = self._request("observe", check)
        if view["seq"] < self.sequence:
            raise PermissionError("Freefall's screen stream restarted. Ask Ken again.")
        self.sequence = view["seq"]
        mode = view["mode"]
        if self.mode and mode != self.mode:
            raise PermissionError("Freefall changed modes. Stop and ask the user to check Freefall.")
        self.mode = mode
        data = base64.b64decode(view["jpeg"], validate=True)
        with av.open(io.BytesIO(data), format="mjpeg") as picture:
            video = picture.streams.video[0]
            size = video.width, video.height
        if min(size) <= 0:
            raise PermissionError("Freefall returned an unreadable screen.")
        return data, size, mode

    def perform(self, kind, value, check):
        if self.mode not in ("drive", "background"):
            raise PermissionError("Freefall is in a view-only mode. No input sent. Select Background or approve Drive in Freefall.")
        result = self._request("act", check, lines=[_command(kind, value)])
        if not result or not result[-1].endswith(" (ok)"):
            raise PermissionError("Freefall didn't confirm the action. Stop and check the app before trying again.")
