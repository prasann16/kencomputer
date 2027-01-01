"""macOS desktop I/O for computer.py. Load system frameworks only on the first explicit tool call."""
from __future__ import annotations

import ctypes as c
import functools
import subprocess
import tempfile
import time
import weakref
from pathlib import Path
from typing import NamedTuple

import chrome_allow

# Physical macOS virtual key codes. Text goes through Unicode events, never the clipboard.
KEYS = dict(zip("asdfhgzxcv", range(10)))
KEYS.update(dict(zip("bqweryt123465=97-80]ou[ip", range(11, 36))))
KEYS.update({"return": 36, "enter": 36, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46, "tab": 48,
             "space": 49, "backspace": 51, "escape": 53, "home": 115, "pageup": 116, "delete": 117,
             "end": 119, "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126})
FLAGS = {"shift": 1 << 17, "ctrl": 1 << 18, "alt": 1 << 19, "option": 1 << 19, "cmd": 1 << 20}


def shortcut(key):
    *mods, key = key.strip().lower().split("+")
    if key not in KEYS or any(m not in FLAGS for m in mods):
        raise ValueError("Use a letter, digit or navigation key with optional cmd, ctrl, option or shift.")
    flags = 0
    for mod in mods:
        flags |= FLAGS[mod]
    return KEYS[key], flags


def keyboard_layout():
    """Query the current input source in a fresh main thread. Ken's asyncio loop may miss layout changes."""
    script = ("ObjC.import('Carbon'); "
              "var source = $.TISCopyCurrentKeyboardInputSource(); "
              "ObjC.unwrap(ObjC.castRefToObject($.TISGetInputSourceProperty(source, $.kTISPropertyInputSourceID)))")
    try:
        return subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", script],
                              capture_output=True, text=True, timeout=3, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


class Point(c.Structure):
    _fields_ = [("x", c.c_double), ("y", c.c_double)]


class Rect(c.Structure):
    _fields_ = [("origin", Point), ("size", Point)]


@functools.lru_cache(maxsize=1)
def _load():
    ax, cf = chrome_allow._load()
    cg = c.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    p, i, u, b = c.c_void_p, c.c_int, c.c_uint, c.c_bool
    for lib, name, result, args in (
        (cf, "CFUserNotificationDisplayAlert", i, [c.c_double, c.c_ulong, *([p] * 8), c.POINTER(c.c_ulong)]),
        (cf, "CFDictionaryCreate", p, [p, c.POINTER(p), c.POINTER(p), c.c_long, p, p]),
        (cf, "CFDictionaryGetValue", p, [p, p]),
        (cf, "CFEqual", b, [p, p]),
        (ax, "AXIsProcessTrustedWithOptions", b, [p]),
        (ax, "AXUIElementCreateSystemWide", p, []),
        (ax, "AXUIElementGetPid", i, [p, c.POINTER(i)]),
        (ax, "AXValueGetTypeID", c.c_ulong, []),
        (ax, "AXValueGetValue", b, [p, u, p]),
        (cg, "CGPreflightScreenCaptureAccess", b, []),
        (cg, "CGRequestScreenCaptureAccess", b, []),
        (cg, "CGSessionCopyCurrentDictionary", p, []),
        (cg, "CGMainDisplayID", u, []),
        (cg, "CGDisplayBounds", Rect, [u]),
        (cg, "CGEventCreate", p, [p]),
        (cg, "CGEventGetLocation", Point, [p]),
        (cg, "CGEventCreateMouseEvent", p, [p, u, Point, u]),
        (cg, "CGEventSetIntegerValueField", None, [p, u, c.c_int64]),
        (cg, "CGEventCreateScrollWheelEvent2", p, [p, u, u, i, i, i]),
        (cg, "CGEventCreateKeyboardEvent", p, [p, c.c_ushort, b]),
        (cg, "CGEventSetFlags", None, [p, c.c_uint64]),
        (cg, "CGEventKeyboardSetUnicodeString", None, [p, c.c_ulong, p]),
        (cg, "CGEventPost", None, [u, p]),
    ):
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = result, args
    return ax, cf, cg


def _string(cf, value):
    return cf.CFStringCreateWithCString(None, value.encode(), chrome_allow.UTF8)


def confirm(request, provider, freefall):
    _, cf, _ = _load()
    response = c.c_ulong(3)
    scope = ("Ken can click and type through Freefall. Freefall’s configured services may process your screen "
             f"and actions. Ken sends Freefall’s shared view to {provider}. Press Esc twice in Freefall to stop."
             if freefall else f"Ken can click and type and send screenshots of your entire main display to {provider}. "
             "Leave the pointer in the top-left corner to stop.")
    message = (scope + " Access lasts for this reply (up to 15 minutes). Hide sensitive windows first. "
               "You can stop the reply in Ken.\n\nYour request — " + " ".join(request.split())[:180])
    strings = [_string(cf, s) for s in ("Let Ken use this Mac?", message, "Don’t Allow", "Allow Once")]
    try:
        # A local console alert, even when Ken runs as a LaunchAgent. Return and timeout both deny.
        status = cf.CFUserNotificationDisplayAlert(40, 2, None, None, None, *strings, None, c.byref(response))
        return status == 0 and response.value == 1
    finally:
        for value in strings:
            cf.CFRelease(value)


def request_permissions():
    ax, cf, cg = _load()
    if not ax.AXIsProcessTrusted():
        key = c.c_void_p.in_dll(ax, "kAXTrustedCheckOptionPrompt")
        yes = c.c_void_p.in_dll(cf, "kCFBooleanTrue")
        options = cf.CFDictionaryCreate(None, c.byref(key), c.byref(yes), 1, None, None)
        try:
            ax.AXIsProcessTrustedWithOptions(options)
        finally:
            cf.CFRelease(options)
        raise PermissionError("Enable Accessibility for Ken in System Settings → Privacy & Security, then ask again.")
    if not cg.CGPreflightScreenCaptureAccess() and not cg.CGRequestScreenCaptureAccess():
        raise PermissionError("Enable Screen & System Audio Recording for Ken in Privacy & Security, restart Ken and ask again.")


def _check_session(cf, cg):
    session = cg.CGSessionCopyCurrentDictionary()
    if not session:
        raise PermissionError("No Mac desktop session.")
    try:
        yes = c.c_void_p.in_dll(cf, "kCFBooleanTrue").value

        def flag(name):
            key = _string(cf, name)
            try:
                return cf.CFDictionaryGetValue(session, key) == yes
            finally:
                cf.CFRelease(key)

        if not flag("kCGSSessionOnConsoleKey") or flag("CGSSessionScreenIsLocked"):
            raise PermissionError("The Mac is locked or the desktop is inactive.")
    finally:
        cf.CFRelease(session)
    event = cg.CGEventCreate(None)
    if not event:
        raise PermissionError("Cannot check the pointer.")
    point = cg.CGEventGetLocation(event)
    cf.CFRelease(event)
    if 0 <= point.x < 5 and 0 <= point.y < 5:
        raise PermissionError("Mac control stopped at the top-left corner.")


def _position(tree, element):
    if element:
        value = tree._value(element, "AXPosition")
        point = Point()
        if (value and tree.cf.CFGetTypeID(value) == tree.ax.AXValueGetTypeID()
                and tree.ax.AXValueGetValue(value, 1, c.byref(point))):
            return point.x, point.y
    return None


class _Element:
    """Keep the AX identity while a frame is valid, even if typing changes its title or position."""

    def __init__(self, cf, element):
        self.cf = cf
        self.value = cf.CFRetain(element)
        weakref.finalize(self, cf.CFRelease, self.value)

    def __eq__(self, other):
        return isinstance(other, _Element) and self.cf.CFEqual(self.value, other.value)


class Target(NamedTuple):
    display: int
    width: int
    height: int
    pid: int
    title: str
    window_position: tuple | None
    field_position: tuple | None
    window: _Element | None = None
    field: _Element | None = None

    def same_field(self, other):
        return (self.field is not None and self.field == other.field and self.window == other.window
                and self.pid == other.pid and self.display == other.display
                and self.width == other.width and self.height == other.height)


def target():
    """Only keep the display geometry and focus identity in memory. Never log window titles."""
    ax, cf, cg = _load()
    _check_session(cf, cg)
    if not ax.AXIsProcessTrusted() or not cg.CGPreflightScreenCaptureAccess():
        raise PermissionError("Check Ken’s Accessibility and Screen Recording access in System Settings.")
    display = cg.CGMainDisplayID()
    size = cg.CGDisplayBounds(display).size
    tree = chrome_allow._Tree()
    try:
        system = ax.AXUIElementCreateSystemWide()
        tree.held.append(system)
        ax.AXUIElementSetMessagingTimeout(system, 1.0)
        app = tree._value(system, "AXFocusedApplication")
        pid = c.c_int()
        if not app or ax.AXUIElementGetPid(app, c.byref(pid)):
            raise ValueError("Could not verify the active Mac app. Wait for it to settle and check mac_screen.")
        ax.AXUIElementSetMessagingTimeout(app, 1.0)
        window = tree._value(app, "AXFocusedWindow")
        field = tree._value(app, "AXFocusedUIElement")
        if field and tree.text(field, "AXSubrole") == "AXSecureTextField":
            raise PermissionError("A password field is active. Let the user take over.")
        return Target(display, int(size.x), int(size.y), pid.value, tree.text(window, "AXTitle") if window else "",
                      _position(tree, window), _position(tree, field),
                      _Element(cf, window) if window else None, _Element(cf, field) if field else None)
    finally:
        tree.close()


def capture(target):
    width, height = target.width, target.height
    scale = min(1, 1440 / max(width, height))
    size = round(width * scale), round(height * scale)
    with tempfile.TemporaryDirectory(prefix="ken-screen-") as directory:
        path = Path(directory) / "screen.jpg"
        for command in (["/usr/sbin/screencapture", "-x", "-m", "-t", "jpg", str(path)],
                        ["/usr/bin/sips", "-z", str(size[1]), str(size[0]), str(path)]):
            subprocess.run(command, timeout=8, check=True, capture_output=True)
        return path.read_bytes(), size


def perform(kind, value, expected, size, check):
    _, cf, cg = _load()

    def ready(continuing=False):
        current = target()
        if current != expected and not (continuing and expected.same_field(current)):
            raise ValueError("Focus changed. Check mac_screen before continuing. Some input may have been sent.")
        if kind in ("key", "type"):
            focus = current.field_position or current.window_position
            if not focus or not (0 <= focus[0] < current.width and 0 <= focus[1] < current.height):
                raise ValueError("Ken can't verify keyboard focus on the main display. Select a visible field first.")
        # Accessibility queries can take time. Recheck the corner and revocation after them.
        _check_session(cf, cg)
        check()

    def post(event, *, count=0, flags=0, text=b""):
        if not event:
            raise PermissionError("Could not create a Mac input event.")
        try:
            cg.CGEventSetFlags(event, flags)
            if count:
                cg.CGEventSetIntegerValueField(event, 1, count)  # kCGMouseEventClickState
            if text:
                cg.CGEventKeyboardSetUnicodeString(event, len(text) // 2, text)
            cg.CGEventPost(0, event)
        finally:
            cf.CFRelease(event)

    if kind in ("key", "type"):
        code, flags = shortcut(value) if kind == "key" else (0, 0)
        # Ten code points fit in twenty UTF-16 units, including surrogate pairs.
        chunks = [value[i:i + 10] for i in range(0, len(value), 10)] if kind == "type" else [""]
        for i, chunk in enumerate(chunks):
            ready(continuing=i > 0)
            for down in (True, False):
                post(cg.CGEventCreateKeyboardEvent(None, code, down), flags=flags, text=chunk.encode("utf-16-le"))
            time.sleep(0.02)
        return

    x, y, lines = value
    point = Point(x * expected.width / size[0], y * expected.height / size[1])
    if point.x < 5 and point.y < 5:
        raise ValueError("The top-left corner is reserved for stopping.")
    ready()
    post(cg.CGEventCreateMouseEvent(None, 5, point, 0))  # mouse moved
    if kind == "move":
        return
    time.sleep(0.05)
    ready()
    if kind == "scroll":
        post(cg.CGEventCreateScrollWheelEvent2(None, 1, 1, -lines, 0, 0))
        return
    right = kind == "right_click"
    for count in range(1, 3 if kind == "double_click" else 2):
        if count == 2:  # click one can legitimately focus the target window
            _check_session(cf, cg)
            check()
        for event in ((3, 4) if right else (1, 2)):  # right/left down, up
            post(cg.CGEventCreateMouseEvent(None, event, point, int(right)), count=count)
        time.sleep(0.05)
