"""Usage: how much of the AI plan is used, and how much of this computer's memory, for /usage, a
heads-up before the plan runs out, and one when the computer is running out of memory or disk.

Claude Code reports the plan's usage windows (5 hour, weekly) as rate limit events, only when they
change; Codex reports the ChatGPT plan's after each turn. Ken keeps the latest reading of each window
in usage.json. When a window gets near its limit, Ken says so once, with when it resets, so running
out never comes as a surprise.

With more than one Claude account (accounts.py) each account's readings are kept apart: the first account's
under "claude" as always, an added one's under "claude@<id>". "The Claude plan" then means the account in use.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger("ken")

WINDOW_NAMES = {"five_hour": "5 hour", "seven_day": "weekly", "monthly": "monthly", "seven_day_opus": "weekly Opus",
                "seven_day_sonnet": "weekly Sonnet", "overage": "extra usage", "seven_day_overage_included": "weekly Fable"}


def window_name(name: str) -> str:
    """A window as people say it. One Claude adds later still reads as words, never seven_day_something."""
    if name in WINDOW_NAMES:
        return WINDOW_NAMES[name]
    words = name.replace("seven_day", "weekly").replace("five_hour", "5 hour").replace("overage", "extra usage")
    return " ".join(words.replace("_", " ").split())
PLAN_NAMES = {"claude": "Claude", "codex": "ChatGPT"}
WARN_AT = 90  # % of a window used when Ken gives the heads-up
LOW_MEMORY_FOR = 120  # seconds memory must stay critical before Ken says so (a short spike isn't news)
# The disk: below DISK_STOP % the nightly review keeps an eye on it (see bot.NEW_NIGHTLY_TAIL). At DISK_STOP %, and only
# while little is left (DISK_STOP_GB: a big Mac at 90% still has plenty of room), Ken stops all work and pauses
# scheduled jobs so it can't fill up, and tells them at once with a ready list of what could be cleared. Nothing is
# ever cleared without their yes (a leftover may be the draft they want back, a browser folder their sign-ins).
DISK_STOP, DISK_STOP_GB = 90, 5
DISK_EASE = 5  # % below the line before it counts as room again, so hovering at it doesn't repeat the message


# ------------------------------------------------------------------ the plan

def readings_from(raw: dict, now: float | None = None) -> dict[str, dict]:
    """One Claude rate limit event as {window: {pct, resets_at, status, at}}. The windows' utilization comes
    in raw["unifiedWindows"] (the SDK's own utilization field stays empty); status is for rateLimitType."""
    now = time.time() if now is None else now
    out: dict[str, dict] = {}
    for name, w in (raw.get("unifiedWindows") or {}).items():
        if isinstance(w, dict):
            out[name] = {"pct": _pct(w.get("utilization")), "resets_at": w.get("resetsAt"), "at": now}
    kind = raw.get("rateLimitType")
    if kind:
        w = out.setdefault(kind, {"pct": None, "resets_at": None, "at": now})
        w["status"] = raw.get("status")
        if raw.get("resetsAt"):
            w["resets_at"] = raw["resetsAt"]
        if w["pct"] is None:
            w["pct"] = _pct(raw.get("utilization"))
    return out


def codex_readings(snapshot: dict, now: float | None = None) -> dict[str, dict]:
    """Codex's rateLimits (a primary and a secondary window, each usedPercent and resetsAt) the same way."""
    now = time.time() if now is None else now
    out: dict[str, dict] = {}
    for key in ("primary", "secondary"):
        w = snapshot.get(key)
        if not isinstance(w, dict) or w.get("usedPercent") is None:
            continue
        mins = w.get("windowDurationMins") or 0
        name = ({300: "five_hour", 10080: "seven_day", 43200: "monthly"}.get(mins)
                or (f"{mins // 60} hour" if mins < 2880 else f"{mins // 1440} day") if mins else key)
        out[name] = {"pct": float(w["usedPercent"]), "resets_at": w.get("resetsAt"), "at": now}
        if snapshot.get("rateLimitReachedType") and w["usedPercent"] >= 100:
            out[name]["status"] = "rejected"
    return out


def _pct(v) -> float | None:
    return round(float(v) * 100, 1) if isinstance(v, (int, float)) else None


def near_limit(w: dict, now: float) -> bool:
    """Close enough to the limit to say so; a window past its reset no longer counts."""
    if w.get("resets_at") and w["resets_at"] <= now:
        return False
    if w.get("status") == "rejected":
        return True
    # The plan's own "warning" status comes earlier than we want; it counts only when there's no percentage.
    return w["pct"] >= WARN_AT if w.get("pct") is not None else w.get("status") == "allowed_warning"


def when(ts: float | None, now: float | None = None) -> str:
    """A reset time as they'd say it: '22:09' today, 'Fri 19:50' this week, 'Nov 23' later."""
    if not ts:
        return "unknown"
    now = time.time() if now is None else now
    t = time.localtime(ts)
    if time.strftime("%Y%m%d", t) == time.strftime("%Y%m%d", time.localtime(now)):
        return time.strftime("%H:%M", t)
    return time.strftime("%a %H:%M" if ts - now < 6 * 86400 else "%b %-d" if os.name != "nt" else "%b %#d", t)


def bar(pct: float, width: int = 10) -> str:
    """A text meter for Telegram, which has no real progress bars: ▰▰▰▱▱▱▱▱▱▱ 30%."""
    filled = max(0, min(width, round(pct / 100 * width)))
    return "▰" * filled + "▱" * (width - filled) + f" {pct:.0f}%"


# ------------------------------------------------------------------ this computer

def _run(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def memory() -> dict:
    """This computer's RAM in bytes: total and available. Empty where unknown."""
    try:
        if sys.platform.startswith("linux"):
            kb = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                key, _, rest = line.partition(":")
                if rest.split():
                    kb[key] = int(rest.split()[0]) * 1024
            return {"total": kb["MemTotal"], "available": kb.get("MemAvailable", kb.get("MemFree", 0))}
        if sys.platform == "darwin":
            total = int(_run("sysctl", "-n", "hw.memsize").strip() or 0)
            out = _run("vm_stat")
            page = int(out.split("page size of")[1].split()[0]) if "page size of" in out else 4096
            pages = {k.strip(): int(v.strip().rstrip(".")) for k, _, v in
                     (line.partition(":") for line in out.splitlines()[1:]) if v.strip().rstrip(".").isdigit()}
            free = sum(pages.get(k, 0) for k in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable"))
            return {"total": total, "available": free * page} if total else {}
        if os.name == "nt":
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("available", ctypes.c_ulonglong)] + [(f"x{i}", ctypes.c_ulonglong) for i in range(5)]
            s = Status()
            s.length = ctypes.sizeof(Status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
                return {"total": s.total, "available": s.available}
    except (OSError, ValueError, KeyError, IndexError, AttributeError):
        pass
    return {}


def ken_memory(root: int | None = None) -> int:
    """RAM used by Ken: this process and everything it started (chats, tools, browsers), in bytes.
    0 where `ps` isn't there (Windows)."""
    rss, kids = {}, {}
    for line in _run("ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "rss=").splitlines():
        parts = line.split()
        if len(parts) == 3 and all(x.isdigit() for x in parts):
            pid, ppid, kb = map(int, parts)
            rss[pid] = kb * 1024
            kids.setdefault(ppid, []).append(pid)
    total, todo = 0, [root or os.getpid()]
    while todo:
        pid = todo.pop()
        total += _own_share(pid, rss.get(pid, 0))
        todo += kids.get(pid, [])
    return min(total, physical_memory() or total)


def _own_share(pid: int, rss: int) -> int:
    """A process's fair share of memory. A browser's many processes share most of theirs, so adding up each one's
    resident size counted it several times (a 4 GB computer was told Ken used 12.7 GB). Linux knows each process's
    share (Pss); elsewhere the resident size is all there is."""
    try:
        for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
            if line.startswith("Pss:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return rss


def physical_memory() -> int:
    """This computer's memory, in bytes (0 where it can't tell): no total can honestly be more than this."""
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return 0


def _mac_pressure() -> int | None:
    """macOS's own memory pressure, the graph in Activity Monitor: 1 normal (green), 2 warning (yellow), 4 critical
    (red). None where it can't be read. Microseconds."""
    try:
        import ctypes
        import ctypes.util

        level, size = ctypes.c_int(), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
        libc = ctypes.CDLL(ctypes.util.find_library("c"))
        if libc.sysctlbyname(b"kern.memorystatus_vm_pressure_level", ctypes.byref(level), ctypes.byref(size), None, 0) == 0:
            return level.value
    except (OSError, AttributeError):
        pass
    return None


def memory_critical() -> bool | None:
    """Is this computer out of memory right now? On a Mac, macOS's own memory pressure is red (the
    graph in Activity Monitor); elsewhere, under 5% is free. None where it can't tell. Microseconds."""
    if sys.platform == "darwin":
        level = _mac_pressure()
        return None if level is None else level >= 4
    mem = memory()
    return 100 * mem["available"] / mem["total"] < 5 if mem.get("total") else None


# Work only counts as too much for the processors when twice as much is waiting as there are cores. Background jobs
# mostly wait on the AI, so a busy processor alone is no reason to hold one back: memory decides.
LOAD_PER_CORE = 2
# The least RAM a job is taken to need. Under pressure macOS compresses what Ken's processes hold, so their measured
# size reads small just when it matters.
JOB_FLOOR = 512 * 2**20


def room_for_more(running: int) -> bool:
    """Can this computer take on one more background job right now? Read now, never a set number, and memory first:
    the free RAM holds another job the size of the work running now (Ken's RAM per piece of work, the chat counted),
    with as much again to spare. On a Mac, macOS's own memory pressure settles the clear cases without measuring:
    green is room, red is none. Yellow is measured like everywhere else: a 16 GB Mac sits in yellow for hours with
    gigabytes still free, and treating it as full kept it at two jobs (owner, 2026-12-27). Last, the processors aren't
    swamped (LOAD_PER_CORE). A few milliseconds."""
    if sys.platform == "darwin" and (level := _mac_pressure()) is not None:
        if level >= 4:
            return False
        roomy = level == 1
    else:
        roomy = None
    if not roomy:
        mem, per = memory(), ken_memory() / (running + 1)
        if not mem.get("total") or not per:  # can't tell (Windows has no ps): only stop when memory is nearly gone
            if memory_critical():
                return False
        elif mem["available"] < 2 * max(per, JOB_FLOOR):
            return False
    try:
        if hasattr(os, "getloadavg") and os.getloadavg()[0] >= LOAD_PER_CORE * (os.cpu_count() or 1):
            return False
    except OSError:
        pass
    return True


def weighed(input: float = 0, output: float = 0, cache_read: float = 0, cache_write: float = 0) -> float:
    """Tokens weighed by what they cost, in plain input tokens: text the AI writes costs about five times what it
    reads, and re-reading what it has already seen (the cache) about a tenth. A job's budget counts these, so a long
    conversation re-read at every step doesn't look fifty times dearer than it is."""
    return input + 5 * output + 0.1 * cache_read + 1.25 * cache_write


def app_name(command: str) -> str:
    """The name someone would know a program by: the app it belongs to ('Google Chrome' for its
    helpers), else the program's name, without a reverse-DNS prefix ('VirtualMachine')."""
    app = next((part[:-4] for part in command.split("/") if part.endswith(".app")), None)
    if app:
        return app
    name = os.path.basename(command).removesuffix(".exe")
    return name.rsplit(".", 1)[-1] if name.count(".") >= 2 and " " not in name else name


def biggest_app() -> tuple[str, int]:
    """The program using the most memory, all its processes added up (a browser's helpers count as
    the browser), leaving out Ken's own: ('Google Chrome', bytes). ('', 0) where `ps` isn't there."""
    mine = set()
    rows = []
    for line in _run("ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "rss=", "-o", "comm=").splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit():
            rows.append((int(parts[0]), int(parts[1]), int(parts[2]) * 1024, parts[3]))
    kids: dict[int, list[int]] = {}
    for pid, ppid, _, _ in rows:
        kids.setdefault(ppid, []).append(pid)
    todo = [os.getpid()]
    while todo:
        pid = todo.pop()
        mine.add(pid)
        todo += kids.get(pid, [])
    by: dict[str, int] = {}
    for pid, _, rss, comm in rows:
        if pid in mine:
            continue
        by[app_name(comm)] = by.get(app_name(comm), 0) + _own_share(pid, rss)
    top = max(by.items(), key=lambda kv: kv[1], default=("", 0))
    return (top[0], min(top[1], physical_memory() or top[1]))


def gb(n: float) -> str:
    return f"{n / 1024 ** 3:.1f}GB"


# ------------------------------------------------------------------ readings and /usage

class Usage:
    """The latest plan readings and which heads-ups Ken has already given, in usage.json."""

    def __init__(self, home: Path, say: Callable[[str], None] = lambda text: None,
                 jobs: Callable[[], list[str]] = lambda: []) -> None:
        self.path = Path(home) / "usage.json"
        self.say = say  # one message to them, in the app and on the phone
        self.jobs = jobs  # Ken's background jobs running now, by name
        self.account: Callable[[], str] | None = None  # the Claude account in use (accounts.py)
        self.several: Callable[[], bool] = lambda: False  # more than one Claude account signed in
        self.account_label: Callable[[str], str] = lambda aid: aid
        self._low_since: float | None = None  # when memory went critical, while it is
        self.disk_full = False  # the disk is past DISK_STOP: no scheduled jobs until there's room

    def load(self) -> dict:
        try:
            state = json.loads(self.path.read_text())
            return state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, state: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        tmp.replace(self.path)

    def _key(self, plan: str, account: str | None = None) -> str:
        """Where a plan's readings are kept: Claude's are per account once there are several (the first one's stay
        under "claude", so one account is exactly as before)."""
        if plan != "claude":
            return plan
        if account is None and self.account is not None:
            try:
                account = self.account()
            except Exception:
                account = None
        return "claude" if not account or account == "main" else f"claude@{account}"

    def record(self, raw: dict, now: float | None = None, account: str | None = None) -> None:
        """A Claude rate limit event from any session; `account`: the one that session runs on, with several."""
        self._keep("claude", readings_from(raw, now), now, account or "main")

    def record_windows(self, account: str, windows: dict[str, dict], now: float | None = None) -> None:
        """An account's limits as Claude just gave them when asked (accounts.probe), kept like any reading."""
        self._keep("claude", windows, now, account or "main")

    def read_at(self, account: str) -> float:
        """When this Claude account's limits were last read (0: never)."""
        return max((w.get("at") or 0 for w in self.load().get(self._key("claude", account or "main"), {}).values()), default=0)

    def forget(self, account: str) -> None:
        """An account was removed: its readings go too."""
        state, key = self.load(), self._key("claude", account)
        if key != "claude" and state.pop(key, None) is not None:
            state["said"] = {k: v for k, v in state.get("said", {}).items() if not k.startswith(key + ":")}
            self.save(state)

    def record_codex(self, snapshot: dict, now: float | None = None) -> None:
        """Codex's reading of the ChatGPT plan, after a turn or for /usage."""
        self._keep("codex", codex_readings(snapshot, now), now)

    def _keep(self, plan: str, readings: dict[str, dict], now: float | None, account: str | None = None) -> None:
        """Keep each window's newest reading, and give the heads-up once per window near its limit."""
        now = time.time() if now is None else now
        try:
            state, key = self.load(), self._key(plan, account)
            windows, said = state.setdefault(key, {}), state.setdefault("said", {})
            # With several accounts the heads-up names the one it is about.
            whose = f'“{self.account_label(account)}” Claude account' if plan == "claude" and account and self.several() \
                else f"{PLAN_NAMES[plan]} plan"
            for name, w in readings.items():
                old = windows.get(name, {})
                if w.get("status") is None and old.get("resets_at") == w.get("resets_at"):
                    w["status"] = old.get("status")  # the status only comes with the window it's about
                windows[name] = w = {k: v for k, v in w.items() if v is not None}
                if near_limit(w, now) and said.get(f"{key}:{name}") != w.get("resets_at"):
                    said[f"{key}:{name}"] = w.get("resets_at")
                    used = f"{w['pct']:.0f}%" if w.get("pct") is not None else "nearly all"
                    window = window_name(name)
                    self.say(f"Heads-up: you've used {used} of your {whose}'s {window} limit. "
                             f"It resets {when(w.get('resets_at'), now)}.")
            self.save(state)
        except Exception as e:
            log.warning("couldn't save the usage reading: %s", e)

    def limits(self, now: float | None = None) -> dict[str, list[dict]]:
        """Settings → AI: each plan's current windows (label, % used, reset time), from the readings that came
        with replies. Nothing is asked of Claude or ChatGPT for this."""
        now = time.time() if now is None else now
        state = self.load()
        return {plan: self._rows(state.get(self._key(plan), {}), now) for plan in PLAN_NAMES}

    def account_limits(self, account: str, now: float | None = None) -> list[dict]:
        """One Claude account's windows, as `limits` gives the plan's: each account's row in Settings → AI."""
        return self._rows(self.load().get(self._key("claude", account or "main"), {}), time.time() if now is None else now)

    @staticmethod
    def _rows(windows: dict, now: float) -> list[dict]:
        order = sorted(windows, key=lambda k: list(WINDOW_NAMES).index(k) if k in WINDOW_NAMES else 99)
        return [{"label": window_name(n).capitalize(), "pct": w.get("pct"), "resets_at": w.get("resets_at"),
                 "reset": when(w.get("resets_at"), now), "near": near_limit(w, now)}
                for n in order if (w := windows[n]) and not (w.get("resets_at") and w["resets_at"] <= now)]

    def resets(self, plan: str, now: float | None = None) -> str:
        """When a plan that hit its limit opens again: the latest reset among the windows at their limit."""
        now = time.time() if now is None else now
        full = [w["resets_at"] for w in self.load().get(self._key(plan), {}).values() if w.get("resets_at") and w["resets_at"] > now
                and (w.get("status") == "rejected" or (w.get("pct") or 0) >= 100)]
        return when(max(full), now) if full else ""

    def reset_at(self, plan: str, now: float | None = None) -> float | None:
        """resets, as epoch seconds (None when no window of the plan is at its limit): when a paused job may resume."""
        now = time.time() if now is None else now
        full = [w["resets_at"] for w in self.load().get(self._key(plan), {}).values() if w.get("resets_at") and w["resets_at"] > now
                and (w.get("status") == "rejected" or (w.get("pct") or 0) >= 100)]
        return max(full) if full else None

    def report(self, backend: str, now: float | None = None, mem: dict | None = None, ken: int | None = None) -> str:
        """/usage: each window's meter and when it resets, then this computer's memory."""
        now = time.time() if now is None else now
        plan = PLAN_NAMES.get(backend, backend)
        windows = self.load().get(self._key(backend), {})
        lines = [f"Your {plan} plan:"]
        if not windows:
            lines.append(f"No reading yet. {plan} reports it as you chat, so ask again after a reply.")
        for name in sorted(windows, key=lambda k: list(WINDOW_NAMES).index(k) if k in WINDOW_NAMES else 99):
            w = windows[name]
            label = window_name(name).capitalize()
            if w.get("resets_at") and w["resets_at"] <= now:
                lines.append(f"{label}: reset at {when(w['resets_at'], now)}")
                continue
            used = bar(w["pct"]) if w.get("pct") is not None else (w.get("status") or "no %").replace("_", " ")
            lines.append(f"{label}  {used} · resets {when(w.get('resets_at'), now)}")
        mem = memory() if mem is None else mem
        if mem.get("total"):
            used = mem["total"] - mem["available"]
            lines += ["", "This computer:", f"Memory  {bar(100 * used / mem['total'])} · {gb(used)} of {gb(mem['total'])}"]
            ken = ken_memory() if ken is None else ken
            if ken:
                lines.append(f"Ken is using {gb(ken)} of it")
        return "\n".join(lines)

    # -- running out of memory

    def low_memory(self, critical: bool | None, now: float | None = None) -> bool:
        """Whether to say it now: memory critical for LOW_MEMORY_FOR seconds, and not said yet today."""
        now = time.time() if now is None else now
        if not critical:
            self._low_since = None
            return False
        self._low_since = self._low_since or now
        if now - self._low_since < LOW_MEMORY_FOR:
            return False
        state, today = self.load(), time.strftime("%Y-%m-%d", time.localtime(now))
        if state.get("memory_said") == today:
            return False
        state["memory_said"] = today
        self.save(state)
        return True

    def low_memory_text(self, app: tuple[str, int], ken: int, jobs: list[str]) -> str:
        computer = "Mac" if sys.platform == "darwin" else "computer"
        if not (ken or app[1]):  # no `ps` (Windows): who's using it is unknown
            return f"Your {computer} is running out of memory. Closing some apps or windows will help."
        if ken >= app[1]:
            what = f' for the background job "{jobs[0]}"' if len(jobs) == 1 else " for background jobs" if jobs else ""
            return (f"Your {computer} is running out of memory, and Ken is using {gb(ken)} of it{what}. "
                    "Say stop if you want me to stop.")
        return (f"Your {computer} is running out of memory. {app[0]} is using {gb(app[1])}. "
                "Closing it, or some of its windows, will help.")

    # -- the disk filling up

    def disk_check(self, total: int, free: int) -> bool:
        """True once each time the disk gets past DISK_STOP; it stays full (disk_full) until it's DISK_EASE % under."""
        pct, state = 100 * (total - free) / total, self.load()
        was = state.get("disk_level") == DISK_STOP  # an older Ken also kept 80 here, for a warning since dropped
        low = free < DISK_STOP_GB * 1024 ** 3
        self.disk_full = low and pct >= DISK_STOP - (DISK_EASE if was else 0)
        if self.disk_full != was:
            state["disk_level"] = DISK_STOP if self.disk_full else 0
            self.save(state)
        return self.disk_full and not was

    def clear_brief(self, total: int, free: int) -> str:
        """The background job's brief: find what could go and write the one question for them. The job deletes
        nothing; Ken deletes only what they say yes to, from the paths the job lists."""
        pct, home = f"{100 * (total - free) / total:.0f}", self.path.parent
        return (f"The disk on this computer is {pct}% full ({gb(free)} left), so Ken has paused all work until there's "
                f"room again. Run ONE du over every folder where files are kept, together so a file kept in two places "
                f"counts once: the workspace {home / 'work'} (videos, renders, documents, sent-files), their uploads in "
                f"{home / 'inbox'}, any agents' folders in {home / 'agents'}, {home / 'outbox'}, temp files in /tmp and "
                "caches like ~/.cache/pip and ~/.npm/_cacache. A file kept in two places (the same file, linked) frees "
                "nothing until both go: count and offer it once. Delete nothing and move nothing: they decide. Group what could go by what it is, "
                "each clearly labeled with its size and what they'd want to know (still on Drive or on their phone, "
                "the finished version is kept, still being worked on). Never list a browser profile or signed-in "
                f"browser ({home / 'signin-browser'}, /tmp/puppeteer_dev_chrome_profile-*, any Chrome or Chromium "
                "user-data folder): clearing one signs them out of their sites. Your report starts with ONE short, "
                "phone-sized message for them, ending with the question, like: \"Your disk is "
                f"{pct}% full, so I've paused work. I can free about 6 GB: old drafts of 3 reels (2.1 GB, finished "
                "versions kept), copies of your Drive files (3.5 GB, still on Drive), your original clips for the "
                "Albanian food reel (1.8 GB, still on your phone). Which should I clear? Work carries on once "
                "there's room.\" Save the exact paths behind each group to "
                f"{home / 'work' / 'disk-clear-list.txt'} and name that file below the message, for Ken only: when "
                "they say yes (to all or some), Ken deletes only those paths. If nothing is worth offering, say so "
                "in one line.")

    def disk_text(self, total: int, free: int, more: str, listing: bool = False) -> str:
        computer = "Mac" if sys.platform == "darwin" else "computer"
        then = ("I'm putting together a list of what's safe to clear: say yes and work carries on. Or "
                if listing else "Tell me what to do: I can list the biggest files to clear, or ")
        return (f"Your {computer}'s disk is {100 * (total - free) / total:.0f}% full ({gb(free)} left), so I stopped "
                f"what I was doing and paused scheduled jobs before it fills up. {then}{more}")

    async def watch_disk(self, stop_work: Callable, more: str, every: float = 60,
                         ask: Callable[[str], bool] = lambda brief: False) -> None:
        """Once a minute: at DISK_STOP stop all work, then `ask` starts the background job that makes the list (True
        when it started), and they're told at once."""
        while True:
            try:
                d = shutil.disk_usage(self.path.parent)
                if self.disk_check(d.total, d.free):
                    await stop_work()  # first, so the job making the list isn't stopped with the rest
                    text = self.disk_text(d.total, d.free, more, ask(self.clear_brief(d.total, d.free)))
                    log.warning("%s", text)
                    self.say(text)
            except Exception as e:
                log.warning("disk check failed: %s", e)
            await asyncio.sleep(every)


    async def watch_memory(self, every: float = 60) -> None:
        """Once a minute, a microsecond check; the slower look at who's using memory only when it's needed."""
        while True:
            try:
                if self.low_memory(memory_critical()):
                    app, ken = await asyncio.to_thread(biggest_app), await asyncio.to_thread(ken_memory)
                    text = self.low_memory_text(app, ken, self.jobs())
                    log.warning("%s", text)
                    self.say(text)
            except Exception as e:
                log.warning("memory check failed: %s", e)
            await asyncio.sleep(every)
