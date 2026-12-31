"""Clicks Allow on Chrome's "Allow remote debugging?" box, on a Mac, while Ken's own connection is waiting on it.

A backstop: the keeper (browser_keeper.py) is what stops the box coming back. This is for the one time per Chrome
start that it has to appear, so a Mac nobody is sitting at doesn't wait for a click. It works with the screen
locked. It needs the Mac's Accessibility permission for Ken and does nothing without it.

Only the Chrome that listens on the port Ken connects to is touched (by process id: with two Chromes open, looking
one up by name can land on the other), and only a sheet with that exact title. A Chrome in another language keeps
its box: Ken then says to click Allow, as before.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import subprocess
import sys

TITLE, BUTTON = "Allow remote debugging?", "Allow"
UTF8 = 0x08000100
_libs = None


def _load():
    global _libs
    if _libs is None:
        ax, cf = (ctypes.cdll.LoadLibrary(ctypes.util.find_library(name) or f"/System/Library/Frameworks/{name}.framework/{name}")
                  for name in ("ApplicationServices", "CoreFoundation"))
        p, s = ctypes.c_void_p, ctypes.c_char_p
        for lib, name, res, args in (
            (ax, "AXIsProcessTrusted", ctypes.c_bool, []),
            (ax, "AXUIElementCreateApplication", p, [ctypes.c_int]),
            (ax, "AXUIElementSetMessagingTimeout", ctypes.c_int, [p, ctypes.c_float]),
            (ax, "AXUIElementCopyAttributeValue", ctypes.c_int, [p, p, ctypes.POINTER(p)]),
            (ax, "AXUIElementPerformAction", ctypes.c_int, [p, p]),
            (cf, "CFStringCreateWithCString", p, [p, s, ctypes.c_uint32]),
            (cf, "CFStringGetCString", ctypes.c_bool, [p, s, ctypes.c_long, ctypes.c_uint32]),
            (cf, "CFGetTypeID", ctypes.c_ulong, [p]),
            (cf, "CFStringGetTypeID", ctypes.c_ulong, []),
            (cf, "CFArrayGetTypeID", ctypes.c_ulong, []),
            (cf, "CFArrayGetCount", ctypes.c_long, [p]),
            (cf, "CFArrayGetValueAtIndex", p, [p, ctypes.c_long]),
            (cf, "CFRetain", p, [p]),
            (cf, "CFRelease", None, [p]),
        ):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = res, args
        _libs = (ax, cf)
    return _libs


class _Tree:
    """Just enough of the Mac's accessibility tree: an element's text attributes and its children."""

    def __init__(self):
        self.ax, self.cf = _load()
        self.held = []  # everything copied, released together

    def _value(self, element, name: str):
        key = self.cf.CFStringCreateWithCString(None, name.encode(), UTF8)
        out = ctypes.c_void_p()
        err = self.ax.AXUIElementCopyAttributeValue(element, key, ctypes.byref(out))
        self.cf.CFRelease(key)
        if err or not out.value:
            return None
        self.held.append(out.value)
        return out.value

    def text(self, element, name: str) -> str:
        value = self._value(element, name)
        if not value or self.cf.CFGetTypeID(value) != self.cf.CFStringGetTypeID():
            return ""
        buf = ctypes.create_string_buffer(1024)
        return buf.value.decode(errors="replace") if self.cf.CFStringGetCString(value, buf, len(buf), UTF8) else ""

    def children(self, element, name: str = "AXChildren") -> list:
        value = self._value(element, name)
        if not value or self.cf.CFGetTypeID(value) != self.cf.CFArrayGetTypeID():
            return []
        return [self.cf.CFArrayGetValueAtIndex(value, i) for i in range(self.cf.CFArrayGetCount(value))]

    def find(self, element, role: str, title: str, depth: int = 12):
        if self.text(element, "AXRole") == role and self.text(element, "AXTitle") == title:
            return element
        for child in self.children(element) if depth else []:
            if found := self.find(child, role, title, depth - 1):
                return found
        return None

    def press(self, element) -> bool:
        key = self.cf.CFStringCreateWithCString(None, b"AXPress", UTF8)
        try:
            return self.ax.AXUIElementPerformAction(element, key) == 0
        finally:
            self.cf.CFRelease(key)

    def close(self) -> None:
        for value in self.held:
            self.cf.CFRelease(value)
        self.held = []


def listener(port: int) -> int:
    """The process listening on a local port (the Chrome Ken connects to), 0 when it can't be told."""
    try:
        out = subprocess.run(["/usr/sbin/lsof", "-nP", "-a", f"-iTCP@127.0.0.1:{port}", "-sTCP:LISTEN", "-t"],
                             capture_output=True, text=True, timeout=5).stdout.split()
        return int(out[0]) if len(out) == 1 else 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


def allowed() -> bool:
    """Ken may press buttons on this Mac (Privacy & Security, Accessibility)."""
    try:
        return sys.platform == "darwin" and bool(_load()[0].AXIsProcessTrusted())
    except (OSError, AttributeError, TypeError):
        return False


def click_allow(pid: int) -> int:
    """Press Allow on every "Allow remote debugging?" box that Chrome process is showing now. How many were pressed.
    One box is one connection, and a box stays up after the program that asked has gone, so there can be several."""
    if not pid or not allowed():
        return 0
    tree, pressed = _Tree(), 0
    try:
        app = tree.ax.AXUIElementCreateApplication(pid)
        tree.held.append(app)
        tree.ax.AXUIElementSetMessagingTimeout(app, 3.0)  # a busy Chrome must not hold Ken up
        for window in tree.children(app, "AXWindows"):
            for sheet in tree.children(window):
                if tree.text(sheet, "AXRole") == "AXSheet" and tree.text(sheet, "AXTitle") == TITLE:
                    button = tree.find(sheet, "AXButton", BUTTON)
                    pressed += bool(button and tree.press(button))
    finally:
        tree.close()
    return pressed


if __name__ == "__main__":  # python chrome_allow.py <port>: for trying it by hand on a Chrome of your own
    print(click_allow(listener(int(sys.argv[1]))))
