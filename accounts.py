"""More than one Claude sign-in on one Ken.

The first sign-in is where it always was (CLAUDE_CODE_OAUTH_TOKEN in ~/.ken/.env): the "main" account. Nothing moves,
so an install with one account behaves exactly as before. Each account added after it gets a folder of its own:

    ~/.ken/accounts/claude/<id>/token         the sign-in token, readable only by the owner (0600)
    ~/.ken/accounts/claude/<id>/account.json  {"label": ..., "added": ..., "limited_until": ..., "org": ...}

`main` has a folder too once it is renamed or hits a limit, with no token in it. ~/.ken/accounts/claude/current names
the account in use. A session runs on an account by getting that account's token as CLAUDE_CODE_OAUTH_TOKEN in its own
process environment (`env`); Claude Code's config folder stays shared, so a chat carries on in the same conversation
after a move to another account.

An added account signs in the way the first one does (`claude setup-token` and the browser: onboarding.AnotherClaude),
or with a pasted token. Each account's limits (5 hour, weekly) come from the readings Claude sends with replies
(usage.py), kept per account; an account Ken hasn't talked to lately is asked once with a one-word question (`probe`),
which is also how Ken tells two sign-ins of the same account apart ("org": the account's id at Anthropic).

Tokens are never returned by `list`, never logged and never put in an error.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from pathlib import Path

log = logging.getLogger("ken")

MAIN = "main"
LABEL_MAX = 40
TOKEN_RE = re.compile(r"sk-ant-oat[A-Za-z0-9_-]{20,}")
PROBE_MODEL = "claude-haiku-4-5"  # the cheapest: the question is one word and the answer one token
PROBE_EVERY = 600  # seconds a reading stays fresh enough for Settings before an idle account is asked again
SAME = "That’s the same Claude account as “{}”. In the browser, sign out of Claude or switch to the other account, then add it again."


async def probe(token: str) -> dict:
    """Ask Claude one word with this sign-in and read what comes back with every answer: the account's limits
    ("windows", as usage.readings_from gives them), which account it is ("org"), and whether the sign-in still works
    ("refused"). {} when Anthropic can't be reached. Costs a few tokens of the cheapest model."""
    import httpx

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post("https://api.anthropic.com/v1/messages", headers={
                "Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20", "anthropic-version": "2023-06-01"},
                json={"model": PROBE_MODEL, "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}],
                      "system": "You are Claude Code, Anthropic's official CLI for Claude."})
    except httpx.HTTPError:
        return {}
    if r.status_code in (401, 403):
        return {"refused": True}
    return {"org": r.headers.get("anthropic-organization-id", ""), "windows": windows_from(r.headers)}


def windows_from(headers, now: float | None = None) -> dict[str, dict]:
    """The plan's windows from an answer's headers, shaped like usage.readings_from: {window: {pct, resets_at, status, at}}."""
    now = time.time() if now is None else now
    out: dict[str, dict] = {}
    for short, name in (("5h", "five_hour"), ("7d", "seven_day")):
        used, resets = headers.get(f"anthropic-ratelimit-unified-{short}-utilization"), headers.get(f"anthropic-ratelimit-unified-{short}-reset")
        try:
            out[name] = {"pct": round(float(used) * 100, 1), "resets_at": int(float(resets)) if resets else None,
                         "status": headers.get(f"anthropic-ratelimit-unified-{short}-status"), "at": now}
        except (TypeError, ValueError):
            continue
    return out


def clean_label(label: str) -> str:
    return " ".join(str(label or "").split())[:LABEL_MAX]


class Accounts:
    def __init__(self, home: Path, kind: str = "claude") -> None:
        self.root = Path(home) / "accounts" / kind

    # ---- reading

    def _meta(self, aid: str) -> dict:
        try:
            data = json.loads((self.root / aid / "account.json").read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_meta(self, aid: str, **fields) -> None:
        d = self.root / aid
        d.mkdir(parents=True, exist_ok=True)
        with _quiet():
            os.chmod(d, 0o700)
        meta = {**self._meta(aid), **fields}
        tmp = d / "account.json.tmp"
        tmp.write_text(json.dumps({k: v for k, v in meta.items() if v is not None}))
        tmp.replace(d / "account.json")

    def _extra_ids(self) -> list[str]:
        try:
            found = [p.name for p in self.root.iterdir() if p.name != MAIN and (p / "token").is_file()]
        except OSError:
            return []
        return sorted(found, key=lambda a: (self._meta(a).get("added") or 0, a))

    def has_main(self) -> bool:
        return bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY"))

    def ids(self) -> list[str]:
        return ([MAIN] if self.has_main() else []) + self._extra_ids()

    def several(self) -> bool:
        """More than one account signed in: only then does anything here change what Ken does."""
        return len(self.ids()) > 1

    def label(self, aid: str) -> str:
        return self._meta(aid).get("label") or ("Main" if aid == MAIN else aid)

    def limited_until(self, aid: str, now: float | None = None) -> float:
        """When this account's usage limit resets, if it is known to be at its limit now; else 0."""
        until = self._meta(aid).get("limited_until") or 0
        return float(until) if until and until > (now or time.time()) else 0.0

    def list(self) -> list[dict]:
        """Every signed-in account, for screens: id, label, whether it is in use, and its limit. Never a token."""
        current = self.current()
        return [{"id": a, "label": self.label(a), "main": a == MAIN, "current": a == current,
                 "limited_until": self.limited_until(a) or None,
                 **({"refused": True} if self._meta(a).get("refused") else {})} for a in self.ids()]

    def token(self, aid: str) -> str:
        """The account's sign-in, for asking Claude about it ("": the main one signed in with an API key, or gone)."""
        if aid == MAIN:
            return os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
        return self.env(aid).get("CLAUDE_CODE_OAUTH_TOKEN", "")

    def org(self, aid: str) -> str:
        """Which account at Anthropic this sign-in is, once Claude has said. The main one is remembered with a mark of
        its sign-in, so connecting a different account as the main one forgets it."""
        meta = self._meta(aid)
        if aid == MAIN and meta.get("org_of") != _mark(self.token(MAIN)):
            return ""
        return str(meta.get("org") or "")

    def set_org(self, aid: str, org: str) -> None:
        if org and aid in self.ids() and self.org(aid) != org:
            self._save_meta(aid, org=org, **({"org_of": _mark(self.token(MAIN))} if aid == MAIN else {}))

    def set_refused(self, aid: str, refused: bool) -> None:
        """Claude no longer accepts this account's sign-in (or does again): Ken doesn't move to one it refuses."""
        if aid in self.ids() and bool(self._meta(aid).get("refused")) != refused:
            self._save_meta(aid, refused=True if refused else None)

    def same_as(self, org: str) -> str | None:
        """The account already signed in that this one is (the same account at Anthropic), if any."""
        return next((a for a in self.ids() if org and self.org(a) == org), None)

    def find(self, name: str) -> str | None:
        """An account by its label or id, any case."""
        want = clean_label(name).lower()
        if not want:
            return None
        for a in self.ids():
            if want in (a.lower(), self.label(a).lower()):
                return a
        return None

    def current(self) -> str:
        """The account new sessions run on: the saved choice while it is still signed in, else the first."""
        ids = self.ids()
        try:
            saved = (self.root / "current").read_text().strip()
        except OSError:
            saved = ""
        return saved if saved in ids else (ids[0] if ids else MAIN)

    def use(self, aid: str) -> None:
        if aid not in self.ids():
            raise ValueError("There's no such account.")
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "current").write_text(aid + "\n")

    def env(self, aid: str | None = None) -> dict:
        """What a Claude session's process gets so it runs on this account ({}: the main one, as always)."""
        aid = aid or self.current()
        if aid == MAIN:
            return {}
        try:
            token = (self.root / aid / "token").read_text().strip()
        except OSError:
            return {}
        # The main account's API key, if that is how it signed in, must not win over this account's sign-in.
        return {"CLAUDE_CODE_OAUTH_TOKEN": token, "ANTHROPIC_API_KEY": ""} if token else {}

    # ---- changing

    def add(self, label: str, token: str, org: str = "") -> dict:
        """Keep another sign-in in a folder of its own. The same token twice is the same account, and so is a new
        sign-in of an account already here (`org`, when known: every sign-in makes a new token)."""
        found = TOKEN_RE.search(str(token or "").strip())
        if not found:
            raise ValueError("That isn’t a Claude token. It starts with sk-ant-oat.")
        token = found.group(0)
        label = clean_label(label)
        if token == os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
            raise ValueError("That account is already connected.")
        for a in self._extra_ids():
            if self.env(a).get("CLAUDE_CODE_OAUTH_TOKEN") == token:
                raise ValueError("That account is already connected.")
        if same := self.same_as(org):
            raise ValueError(SAME.format(self.label(same)))
        if label and self.find(label):
            raise ValueError("Another account already has that name.")
        aid = uuid.uuid4().hex[:8]
        d = self.root / aid
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        fd = os.open(d / "token", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token + "\n")
        self._save_meta(aid, label=label or self._free_label(), added=time.time(), org=org or None)
        log.info("added a Claude account (%s)", aid)
        return next(a for a in self.list() if a["id"] == aid)

    def _free_label(self) -> str:
        n = len(self.ids())  # the new one is already counted: the second account is "Account 2"
        while self.find(f"Account {n}"):
            n += 1
        return f"Account {n}"

    async def add_checked(self, label: str, token: str) -> tuple[dict, dict]:
        """`add`, after asking Claude about the sign-in: one it refuses is never kept, and neither is a second sign-in
        of an account already here (the browser hands back whichever account it is signed in to, so this is the
        mistake to expect). Returns the account as `list` shows it, and its limits as they are now."""
        found = TOKEN_RE.search(str(token or "").strip())
        if not found:
            raise ValueError("That isn’t a Claude token. It starts with sk-ant-oat.")
        got = await probe(found.group(0))
        if got.get("refused"):
            raise ValueError("Claude didn’t accept that. Check you copied all of it and try again.")
        org = got.get("org") or ""
        if org and not self.org(MAIN) and (main := self.token(MAIN)) and main != found.group(0):
            self.set_org(MAIN, (await probe(main)).get("org") or "")  # the first account, asked once which one it is
        return self.add(label, found.group(0), org), got.get("windows") or {}

    def rename(self, aid: str, label: str) -> None:
        label = clean_label(label)
        if aid not in self.ids() or not label:
            raise ValueError("Give the account a name.")
        if (other := self.find(label)) and other != aid:
            raise ValueError("Another account already has that name.")
        self._save_meta(aid, label=label)

    def remove(self, aid: str) -> None:
        """Forget an added account (the main one is disconnected in Settings, as before)."""
        if aid == MAIN or aid not in self._extra_ids() or not re.fullmatch(r"[0-9a-f]{8}", aid):
            raise ValueError("There's no such account.")
        d = self.root / aid
        for name in ("token", "account.json", "account.json.tmp"):
            with _quiet():
                (d / name).unlink()
        with _quiet():
            d.rmdir()
        log.info("removed a Claude account (%s)", aid)

    # ---- limits

    def mark_limited(self, aid: str, until: float) -> None:
        if aid in self.ids():
            self._save_meta(aid, limited_until=float(until))

    def clear_limit(self, aid: str) -> None:
        if self._meta(aid).get("limited_until"):
            self._save_meta(aid, limited_until=None)

    def available(self, now: float | None = None) -> list[str]:
        return [a for a in self.ids() if not self.limited_until(a, now) and not self._meta(a).get("refused")]

    def next_after(self, aid: str, now: float | None = None) -> str | None:
        """The next account that isn't known to be at its limit, going round from `aid`; None when all are."""
        ids = self.ids()
        if aid in ids:
            i = ids.index(aid)
            ids = ids[i + 1:] + ids[:i]
        for a in ids:
            if a != aid and not self.limited_until(a, now) and not self._meta(a).get("refused"):
                return a
        return None

    def earliest_reset(self, now: float | None = None) -> float:
        """When the first of the limited accounts opens again (0: none is limited)."""
        times = [t for a in self.ids() if (t := self.limited_until(a, now))]
        return min(times) if times else 0.0


def _mark(token: str) -> str:
    """A sign-in's fingerprint: tells one from another, and can't be turned back into it."""
    import hashlib
    return hashlib.sha256(token.encode()).hexdigest()[:16] if token else ""


class _quiet:
    def __enter__(self):
        return self

    def __exit__(self, kind, e, tb):
        return kind is not None and issubclass(kind, OSError)
