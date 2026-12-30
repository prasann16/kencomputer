"""Setting up a Ken stick: plug it in by USB, one click in the app, and it talks to this computer over Wi-Fi.

What set-up does, in order:
1. Asks the stick over USB what it is running. A stick that already has Ken's program skips step 2.
2. Puts Ken's program on it (device/program, written with esptool). A new stick has to be put in its loading mode by
   hand first: hold its power button until the green light blinks. Its chip switches the stick off when a computer
   tries to do that for it, so the app shows that one step.
3. Gives it the Wi-Fi name and password. They go to the stick and are not kept anywhere on this computer.
4. Pairs it: this computer's name and address, the stick's port, and the key it must show on every request
   (stick.py). Then waits until the stick has reached this computer over Wi-Fi, so "ready" means it works.

Looking for a stick only reads the list of USB devices. Nothing is opened or sent until they click Set up.
KEN_STICK_USB names a port to use instead (a stand-in stick for tests), or "off" to never look.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from typing import Callable

import stick as stick_door

log = logging.getLogger("ken.stick")

USB_ID = (0x303A, 0x1001)   # the USB port built into the stick's chip (ESP32-S3)
WRITES = (("0x0", "bootloader.bin"), ("0x8000", "partitions.bin"), ("0xe000", "boot_app0.bin"), ("0x10000", "firmware.bin"))
NOT_REACHED = 2   # the stick's own word for "on Wi-Fi, but this computer didn't answer"
REACHED = 3
PAUSE = 0.25        # seconds between command lines: the stick reads them one at a time
ANSWER_WAIT = 2.5   # seconds to wait for the stick's program to say what it is
REACH_WAIT = 40   # seconds for the stick to join Wi-Fi and reach this computer


def find() -> dict | None:
    """The stick on USB: {"port", "id"}, or None."""
    forced = os.environ.get("KEN_STICK_USB", "")
    if forced == "off":
        return None
    if forced:
        return {"port": forced, "id": "test-stick"}
    if sys.platform != "darwin":
        return None
    try:
        from serial.tools import list_ports
    except ImportError:   # an engine update running on an app from before the stick: nothing to look with
        return None
    for p in list_ports.comports():
        if (p.vid, p.pid) == USB_ID:
            return {"port": p.device, "id": p.serial_number or p.device}
    return None


def ask(port: str, lines: list[str], until: str = "", wait: float = 1.0) -> str:
    """Send command lines to the stick's program and give back what it said."""
    import serial
    with serial.serial_for_url(port, 115200, timeout=0.2) as s:
        time.sleep(PAUSE)
        s.reset_input_buffer()
        s.write(b"\n")   # clears any half line left in the stick's buffer
        s.flush()
        time.sleep(PAUSE / 2)
        for line in lines:
            s.write((line + "\n").encode())
            s.flush()
            time.sleep(PAUSE)
        out, end = b"", time.time() + wait
        while time.time() < end:
            out += s.read(65536)
            if until and re.search(rf"^{re.escape(until)}.*\n".encode(), out, re.M):
                break
        return out.decode(errors="replace")


def status(port: str) -> dict | None:
    """What the stick says about itself, or None when Ken's program isn't the one running on it."""
    try:
        out = ask(port, ["status"], until="STATUS ", wait=ANSWER_WAIT)
    except Exception as e:
        log.info("the stick didn't answer on USB (%s)", type(e).__name__)
        return None
    for line in out.splitlines():
        if line.startswith("STATUS "):
            try:
                return json.loads(line[7:])
            except ValueError:
                return None
    return None


def writer() -> list[str]:
    """The tool that writes the program: esptool, run by Ken's own Python (the Mac app has no other)."""
    if given := os.environ.get("KEN_STICK_WRITER"):
        return shlex.split(given)
    return [sys.executable, "--esptool"] if getattr(sys, "frozen", False) else [sys.executable, "-m", "esptool"]


def write_command(port: str) -> list[str]:
    # The stick switches itself off when it is reset from the computer, so it is never reset before the write
    # (it must already be in its loading mode) and it is started afterwards through its watchdog.
    cmd = [*writer(), "--chip", "esp32s3", "--port", port, "--baud", "921600", "--connect-attempts", "3",
           "--before", "no-reset", "--after", "watchdog-reset", "write-flash", "--flash-mode", "dio", "--flash-size", "8MB"]
    for where, name in WRITES:
        cmd += [where, str(stick_door.PROGRAM / name)]
    return cmd


async def write(port: str, progress: Callable[[int], None]) -> str:
    """Put the program on. "" when it's on; "hold" when the stick isn't in its loading mode; else what went wrong."""
    p = await asyncio.create_subprocess_exec(*write_command(port), stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.STDOUT, stdin=asyncio.subprocess.DEVNULL)
    said, files = "", 0
    while chunk := await p.stdout.read(400):
        text = chunk.decode(errors="replace")
        said = (said + text)[-4000:]
        for pct in re.findall(r"(\d{1,3})(?:\.\d+)?\s?%", text):
            if files == len(WRITES) - 1:   # the last file is the program itself, nearly all of the bytes
                progress(min(100, int(pct)))
            elif int(pct) >= 100:
                files += 1
    code = await p.wait()
    if code == 0:
        return ""
    log.warning("writing the stick's program failed (%s): %s", code, " ".join(said.split())[-400:])
    if re.search(r"Failed to connect|No serial data received|Could not open|Invalid head of packet|Wrong boot mode", said):
        return "hold"
    return "The program couldn’t be put on the stick. Unplug it, plug it in again and try once more."


def wifi_names() -> list[str]:
    """Wi-Fi networks this Mac knows, to offer. macOS doesn't say which one it is on without asking for Location."""
    try:
        ports = subprocess.run(["networksetup", "-listallhardwareports"], capture_output=True, text=True, timeout=5).stdout
        device = re.search(r"Hardware Port: Wi-Fi\nDevice: (\w+)", ports)
        if not device:
            return []
        out = subprocess.run(["networksetup", "-listpreferredwirelessnetworks", device.group(1)],
                             capture_output=True, text=True, timeout=5).stdout
        return [line.strip() for line in out.splitlines()[1:] if line.strip()][:12]
    except (OSError, subprocess.SubprocessError):
        return []


def address() -> tuple[str, str]:
    """This computer as the stick finds it: its name on the network (it follows the computer when its address
    changes) and its address now."""
    try:
        name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        name = ""
    ip = ""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))   # sends nothing: only asks which of this computer's addresses would be used
            ip = s.getsockname()[0]
    except OSError:
        pass
    return name, ip


class Setup:
    """One set-up at a time. `state` is what the app shows: {"step", "percent", "problem", "wifi"}.
    Steps: idle, checking, hold (their one hand step), writing, starting, wifi (waiting for the Wi-Fi form),
    joining, done, failed."""

    def __init__(self, door: stick_door.Stick, changed: Callable[[], None]) -> None:
        self.door, self.changed = door, changed
        self.state: dict = {"step": "idle"}
        self.task: asyncio.Task | None = None
        self.usb: dict | None = None
        self.later: set[str] = set()   # sticks they said "not now" to, until unplugged
        self.holds = 0                 # times the stick wasn't in its loading mode when they said it was

    def view(self) -> dict:
        usb = self.usb
        new = bool(usb) and usb["id"] not in self.door.sticks() and usb["id"] not in self.later
        return {**self.door.status(), "usb": bool(usb), "new": new, "setup": self.state}

    def _set(self, step: str, **more) -> None:
        self.state = {"step": step, **more}
        self.changed()

    async def watch(self) -> None:
        """Notice a stick being plugged in or unplugged, and open the stick's door when one is paired."""
        try:
            await self.door.start()
        except Exception:
            log.exception("the stick's door didn't open")
        while True:
            try:
                usb = await asyncio.to_thread(find)
            except Exception:
                usb = None
            if (usb or {}).get("id") != (self.usb or {}).get("id"):
                if not usb:
                    self.later.clear()
                    if self.state["step"] in ("done", "failed", "hold", "wifi") and not self.busy():
                        self.state = {"step": "idle"}
                self.usb = usb
                self.changed()
            self.usb = usb
            await asyncio.sleep(3)

    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    def not_now(self) -> None:
        if self.usb:
            self.later.add(self.usb["id"])
        if not self.busy():
            self.state = {"step": "idle"}
        self.changed()

    def begin(self, wifi: dict | None = None) -> bool:
        """Start, or carry on after their hand step or the Wi-Fi form. False when a set-up is already at work."""
        if self.busy():
            return False
        self.task = asyncio.ensure_future(self._guarded(wifi))
        return True

    async def _guarded(self, wifi: dict | None) -> None:
        try:
            await self._run(wifi)
        except Exception:
            log.exception("stick set-up failed")
            self._set("failed", problem="Something went wrong on this computer. Unplug the stick, plug it in again and try once more.")

    async def _port(self, seconds: float = 0) -> str:
        """The stick's port now. It is looked up each time: the stick comes back as a new device after a restart."""
        end = time.time() + seconds
        while True:
            usb = await asyncio.to_thread(find)
            if usb or time.time() >= end:
                self.usb = usb or self.usb
                return usb["port"] if usb else ""
            await asyncio.sleep(0.5)

    async def _status(self, seconds: float) -> dict | None:
        end = time.time() + seconds
        while True:
            port = await self._port()
            said = await asyncio.to_thread(status, port) if port else None
            if said or time.time() >= end:
                return said
            await asyncio.sleep(0.5)

    async def _run(self, wifi: dict | None) -> None:
        if not wifi:
            self._set("checking")
        port = await self._port()
        if not port:
            return self._set("failed", problem="The stick isn’t plugged in. Connect it to this computer with its USB cable.")
        said = await self._status(0)
        if not said and wifi:
            return self._set("failed", problem="The stick stopped answering. Unplug it, plug it in again and try once more.")
        if not said:
            # Not Ken's program (a new stick), or it is waiting in its loading mode: put the program on.
            problem = await write(port, lambda pct: self.state.get("percent") != pct and self._set("writing", percent=pct))
            if problem == "hold":
                self.holds += 1
                return self._set("hold", again=self.holds > 1)
            if problem:
                return self._set("failed", problem=problem)
            self._set("starting")
            said = await self._status(25)
            if not said:
                self._set("starting", press=True)   # it didn't come back by itself: one press of its power button
                said = await self._status(90)
            if not said:
                return self._set("failed", problem="The stick didn’t start. Unplug it, plug it in again and try once more.")
        self.holds = 0
        key = self.door.pair()
        if not await self.door.start():
            return self._set("failed", problem=self.door.problem or "This computer couldn’t start listening for the stick.")
        name, ip = address()
        if not ip:
            return self._set("failed", problem="This computer isn’t on a network. Join Wi-Fi, then try again.")
        lines = [f"key {key}", f"host {name}", f"ip {ip}", f"port {stick_door.PORT}"]
        on_wifi = bool(said.get("wifi"))
        if wifi:
            lines.insert(0, f"wifi {wifi['name']}\t{wifi['password']}")
        elif not on_wifi:
            return self._set("wifi", names=await asyncio.to_thread(wifi_names))
        self._set("joining", name=wifi["name"] if wifi else said.get("wifi", ""))
        port = await self._port(5)
        sent = time.time()
        await asyncio.to_thread(ask, port, lines, "", 1.0)
        del lines, key
        # Ready means the stick has reached this computer over Wi-Fi with its new key: the stick says so, and this
        # computer has heard it knock since. (A stick that was paired elsewhere still says "reached" for a moment.)
        end, net = time.time() + REACH_WAIT, 0
        while time.time() < end:
            said = await self._status(3) or {}
            net = said.get("net", 0)
            if net == REACHED and self.door.knocked >= sent:
                self.door.remember((self.usb or {}).get("id", ""))
                return self._set("done")
            await asyncio.sleep(1)
        if net == NOT_REACHED or (on_wifi and not wifi):
            return self._set("wifi", names=await asyncio.to_thread(wifi_names), problem=(
                f"The stick is on “{said.get('wifi') or 'its Wi-Fi'}” but can’t reach this computer from there. "
                "Give it the Wi-Fi this computer is on. (A guest network keeps devices apart: use the main one.)"))
        self._set("wifi", names=await asyncio.to_thread(wifi_names), name=(wifi or {}).get("name", ""), problem=(
            f"The stick couldn’t join “{(wifi or {}).get('name', '')}”. Check the name and password. "
            "It uses 2.4 GHz Wi-Fi, which nearly every home network has."))
