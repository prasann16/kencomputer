"""Job logs and job state: what every background job and scheduled job did, kept as it happens.

Each job gets three files in ~/.ken/logs/jobs/, named by its id (a background job's run id; a scheduled job's
"job-<name>-<date>-<time>"):
- <id>.log: every step with its time (what it said, each tool call and its input, errors, how it ended and the
  report), appended as it happens, so a job cut off by a limit, a crash or a restart still leaves the whole story.
- <id>.state.json: where it got to: status, what it was doing, its last few steps, files it changed, its last
  progress note. Rewritten as it works (at most every few seconds) and whenever it ends or pauses.
- <id>.progress.md: the job's own notes, written by the job itself every ~15 minutes (its brief asks it to).
A later job resuming it, or Ken asked "what happened in that job", reads these instead of guessing.

Logs never hold secrets: every line goes through `redact` first (the job's key values, Ken's own secret environment
values, and anything shaped like a token). Each log is capped (LOG_MAX) and old ones are pruned (KEEP_DAYS, TOTAL_MAX).
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

log = logging.getLogger("ken")

LOG_MAX = 2_000_000  # bytes one job's log may grow to; past it only how it ended is still written
LINE_MAX = 8_000  # characters of one step kept in the log (a report may be longer: REPORT_MAX)
REPORT_MAX = 40_000
KEEP_DAYS = 30
TOTAL_MAX = 200_000_000  # all job logs together; the oldest go first past this
STATE_EVERY = 5.0  # seconds between rewrites of a running job's state file
LAST_STEPS = 8
ALWAYS = ("end", "error", "pause", "resume", "report")  # still written once a log is at its cap

# Shaped like a token: API keys (sk-, sk_live_), GitHub, Slack and AWS keys, a Telegram bot token, a bearer header,
# and a secret-looking assignment (PASSWORD=..., "api_key": "..."). Long hex (git commits) is left alone on purpose.
TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|sk_(?:live|test)_[A-Za-z0-9]{8,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|\d{6,}:[A-Za-z0-9_-]{30,})"
    r"|(?i:\bbearer\s+)[A-Za-z0-9._~+/=-]{12,}"
    r"|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"  # a signed web token (three dotted parts)
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",  # a private key block, whole
    re.S,
)
ASSIGN_RE = re.compile(
    r"""(?i)\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE_KEY)[A-Z0-9_]*)(["']?\s*[:=]\s*["']?)([^\s"'&,;]{6,})""")
SECRET_ENV = re.compile(r"(?i)(TOKEN|SECRET|PASSWORD|PASSWD|KEY|CREDENTIAL|AUTH)")
HIDDEN = "••••••"


def env_secrets() -> list[str]:
    """Values of this process's environment variables whose names look secret (a key added in Brain reaches Ken as
    one): never written to a log as they are."""
    return [v for k, v in os.environ.items() if SECRET_ENV.search(k) and len(v) >= 8]


def redact(text: str, values: Iterable[str] = ()) -> str:
    """`text` without any of `values` (6 characters or more), Ken's secret environment values, or anything shaped like
    a token."""
    if not text:
        return text
    for v in sorted({*values, *env_secrets()}, key=len, reverse=True):
        if v and len(v) >= 6:
            text = text.replace(v, HIDDEN)
    text = TOKEN_RE.sub(HIDDEN, text)
    return ASSIGN_RE.sub(lambda m: m.group(1) + m.group(2) + HIDDEN, text)


# ---- a job stopped by a usage limit, and when the limit resets

# Claude Code: "You've hit your Fable limit · resets Dec 29 at 9am (Europe/Lisbon). Switch to another model to
# continue." / "Claude usage limit reached. Your limit will reset at 3pm (Europe/Lisbon)." Codex: "You've hit your
# usage limit. ... try again in 2 hours 5 minutes." / "... try again at 3:05 PM."
LIMIT_RE = re.compile(r"(?i)hit your\b[^.\n]{0,40}\blimit|usage limit|limit reached|reached your\b[^.\n]{0,40}\blimit"
                      r"|rate[ _-]?limit|out of (?:extra )?usage|\b429\b")
MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_TIME = r"(\d{1,2})(?:[:.](\d{2}))?\s*([ap]\.?m\.?)?"
_AT_RE = re.compile(
    r"(?i)(?:resets?|reset at|reset on|try again)\s+(?:on\s+|at\s+)?"
    r"(?:(?P<wd>mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+)?"
    r"(?:(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s*(?:at\s+)?)?"
    rf"(?P<h>\d{{1,2}})(?:[:.](?P<m>\d{{2}}))?\s*(?P<ap>[ap]\.?m\.?)?(?![\w/])"
    r"(?:\s*\((?P<tz>[A-Za-z_]+(?:/[A-Za-z_+-]+)*)\))?"
)
_IN_RE = re.compile(r"(?i)(?:resets?|try again)\s+in\s+((?:\d+\s*(?:days?|d|hours?|hrs?|h|minutes?|mins?|m)\b[\s,]*(?:and\s+)?)+)")
_PART_RE = re.compile(r"(?i)(\d+)\s*(d|h|m)")


# The AI's whole answer when a limit cut it off: short, and it opens with the limit itself. A job's own report that
# only mentions limits ("Fixed the usage limit banner") is not one.
ONLY_LIMIT_RE = re.compile(r"(?i)^\W*(?:you(?:['’]ve| have)? hit your\b[^.\n]{0,40}\blimit|(?:claude(?: ai)? )?usage limit reached"
                           r"|you(?:['’]ve| have)? reached your\b[^.\n]{0,40}\blimit|you(?:['’]re| are) out of (?:extra )?usage)")


def is_only_limit(text: str) -> bool:
    """Whether a job's final answer is nothing but the plan's limit message (so nothing was done after it)."""
    text = (text or "").strip()
    return 0 < len(text) < 400 and bool(ONLY_LIMIT_RE.match(text))


def is_limit(text: str) -> bool:
    """Whether an error (or a job's last words) says the AI plan's usage limit was hit."""
    return bool(text) and bool(LIMIT_RE.search(text))


def reset_time(text: str, now: float | None = None) -> float | None:
    """When a limit message says the limit resets, as epoch seconds, or None when it doesn't say. A time without a
    date is its next occurrence; a date without a year is the next one; a named time zone is used, else local time."""
    now = time.time() if now is None else now
    if m := _IN_RE.search(text or ""):
        seconds = 0
        for n, unit in _PART_RE.findall(m.group(1)):
            seconds += int(n) * {"d": 86400, "h": 3600, "m": 60}[unit.lower()]
        return now + seconds if seconds else None
    m = _AT_RE.search(text or "")
    if not m:
        return None
    hour, minute, ap = int(m["h"]), int(m["m"] or 0), (m["ap"] or "").replace(".", "").lower()
    if not ap and not m["m"] and not m["mon"]:
        return None  # a bare number ("resets 3") isn't a time
    if ap:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if ap == "pm" else 0)
    if hour > 23 or minute > 59:
        return None
    try:
        tz = ZoneInfo(m["tz"]) if m["tz"] else None
    except Exception:
        tz = None
    here = datetime.fromtimestamp(now, tz) if tz else datetime.fromtimestamp(now)
    if m["mon"]:
        month, day = MONTHS[m["mon"].lower()[:3]], int(m["day"])
        try:
            at = here.replace(month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0)
        except ValueError:
            return None
        if at.timestamp() < now - 86400:  # Jan 2 read on Dec 30: next year
            at = at.replace(year=at.year + 1)
    else:
        at = here.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if at.timestamp() <= now:
            at += timedelta(days=1)
    return at.timestamp()


def when(ts: float, now: float | None = None) -> str:
    """09:00, or Tue 09:00 when it isn't today: when a paused job picks up again, as the jobs screen says it."""
    now = time.time() if now is None else now
    at, today = datetime.fromtimestamp(ts), datetime.fromtimestamp(now)
    return at.strftime("%H:%M") if at.date() == today.date() else at.strftime("%a %d %b %H:%M")


# ---- the files

class JobLogs:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._sizes: dict[str, int] = {}
        self._capped: set[str] = set()
        self._state_at: dict[str, float] = {}

    def path(self, jid: str) -> Path:
        return self.root / f"{safe_id(jid)}.log"

    def state_path(self, jid: str) -> Path:
        return self.root / f"{safe_id(jid)}.state.json"

    def progress_path(self, jid: str) -> Path:
        return self.root / f"{safe_id(jid)}.progress.md"

    def write(self, jid: str, kind: str, text: str, redactor: Callable[[str], str] = redact) -> None:
        """One step, with the time, appended now. Never raises: a log that can't be written never stops a job."""
        try:
            text = redactor(str(text or "")).rstrip()
            limit = REPORT_MAX if kind in ("report", "brief") else LINE_MAX
            if len(text) > limit:
                text = text[:limit] + f" … ({len(text) - limit:,} more characters left out)"
            body = "\n    ".join(text.splitlines()) if text else ""
            line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {kind:<6} {body}\n"
            p = self.path(jid)
            if jid not in self._sizes:
                self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
                self._sizes[jid] = p.stat().st_size if p.exists() else 0
            if self._sizes[jid] + len(line) > LOG_MAX and kind not in ALWAYS:
                if jid in self._capped:
                    return
                self._capped.add(jid)
                line = (f"{time.strftime('%Y-%m-%d %H:%M:%S')} note   The log reached its size cap ({LOG_MAX // 1_000_000} MB): "
                        "later steps are left out; how it ends is still written.\n")
            with open(p, "a", encoding="utf-8") as f:
                f.write(line)
            self._sizes[jid] += len(line.encode("utf-8", "replace"))
        except OSError as e:
            log.warning("couldn't write job log %s: %s", jid, e)

    def save_state(self, jid: str, state: dict, force: bool = False) -> None:
        """Rewrite a job's state file (whole, at once), at most every STATE_EVERY seconds unless `force`."""
        now = time.monotonic()
        if not force and now - self._state_at.get(jid, 0) < STATE_EVERY:
            return
        self._state_at[jid] = now
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            state = {**state, "updated": time.time(), "log": str(self.path(jid)), "progress": str(self.progress_path(jid)),
                     "last_progress": self.last_progress(jid)}
            p = self.state_path(jid)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, p)
        except OSError as e:
            log.warning("couldn't save job state %s: %s", jid, e)

    def state(self, jid: str) -> dict:
        try:
            return json.loads(self.state_path(jid).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def last_progress(self, jid: str) -> str:
        """The last line the job wrote in its progress note."""
        try:
            lines = [ln.strip() for ln in self.progress_path(jid).read_text(encoding="utf-8", errors="replace").splitlines()]
        except OSError:
            return ""
        return redact(next((ln for ln in reversed(lines) if ln and not ln.startswith("#")), ""))[:500]

    def read(self, jid: str, most: int = 400_000) -> str:
        """A job's log, its end when it's longer than `most` characters ("" when there's none)."""
        try:
            with open(self.path(jid), "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - most))
                data = f.read().decode("utf-8", "replace")
        except OSError:
            return ""
        if size > most:
            data = f"(Only the last {most:,} characters of {size:,} are shown.)\n" + data[data.find("\n") + 1:]
        return data

    def latest(self, prefix: str) -> str | None:
        """The id of the newest log whose id starts with `prefix` (a scheduled job's last run)."""
        try:
            # The date and time only after the prefix: "job-brief-" must not find the job "brief-extra".
            found = [p for p in self.root.glob(f"{safe_id(prefix)}*.log")
                     if re.fullmatch(r"\d{8}-\d{6}", p.stem[len(safe_id(prefix)):])]
        except OSError:
            return None
        return max(found, key=lambda p: p.stat().st_mtime).stem if found else None

    def prune(self, keep: Iterable[str] = (), now: float | None = None) -> int:
        """Delete job files older than KEEP_DAYS, then the oldest until all of them are under TOTAL_MAX. Jobs in `keep`
        (running or paused) are never touched. Returns how many files went."""
        now = time.time() if now is None else now
        keep = {safe_id(k) for k in keep}
        try:
            files = [(p.stat().st_mtime, p.stat().st_size, p) for p in self.root.iterdir() if p.is_file()]
        except OSError:
            return 0
        gone, total = 0, sum(s for _, s, _ in files)
        for mtime, size, p in sorted(files, key=lambda x: x[0]):
            jid = p.name.split(".")[0]
            if jid in keep:
                continue
            if mtime < now - KEEP_DAYS * 86400 or total > TOTAL_MAX:
                try:
                    p.unlink()
                except OSError:
                    continue
                gone, total = gone + 1, total - size
                self._sizes.pop(jid, None)
        return gone


def safe_id(jid: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "-", str(jid))[:100] or "job"


def standing_id(name: str, now: float | None = None) -> str:
    """A scheduled job's log id for one of its runs: job-<name>-<date>-<time>."""
    return f"job-{safe_id(name or 'job')[:60]}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}"


def changed_path(name: str, args) -> str:
    """The file a step wrote, for a job's list of files it changed ('' for any other step)."""
    if not isinstance(args, dict):
        return ""
    if name in ("Write", "Edit", "MultiEdit", "NotebookEdit", "write_file", "edit_file"):
        return str(args.get("file_path") or args.get("notebook_path") or args.get("path") or "")[:500]
    return ""


class JobRecord:
    """One job's log and state while it works: every step goes to the log as it happens, and the state file follows
    (status, what it's doing, its last steps, the files it changed)."""

    def __init__(self, logs: JobLogs, jid: str, mask: Callable[[str], str] = lambda t: t, **state) -> None:
        self.logs, self.jid, self.mask = logs, jid, mask
        self.state = {"id": jid, "last_steps": [], "files_changed": [], **state}
        self.session = None

    def redactor(self, text: str) -> str:
        return redact(self.mask(text))

    def write(self, kind: str, text: str) -> None:
        self.logs.write(self.jid, kind, text, self.redactor)
        if kind in ("text", "tool"):
            line = self.redactor(" ".join(str(text).split()))[:200]
            steps = self.state["last_steps"]
            steps.append(f"{time.strftime('%H:%M:%S')} {line}")
            del steps[:-LAST_STEPS]
            self.state["activity"] = line
        self.save()

    def on_step(self, name: str, args) -> None:
        """A step's exact input (the command run, the file written), after the plain line the app shows."""
        try:
            shown = json.dumps(args, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            shown = repr(args)
        # Hidden before it's cut: a secret cut in half would no longer match its own value.
        self.logs.write(self.jid, "input", f"{name} {self.redactor(shown)[:4000]}", self.redactor)
        self.save()

    def save(self, force: bool = False, **fields) -> None:
        self.state.update(fields)
        files = self.state["files_changed"]
        for f in list(getattr(self.session, "files_changed", ()) or ()):
            if f in files:
                files.remove(f)
            files.append(f)
        del files[:-50]
        self.logs.save_state(self.jid, self.state, force)
