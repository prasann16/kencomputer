"""More than one Claude sign-in on one Ken.

The first sign-in is where it always was (CLAUDE_CODE_OAUTH_TOKEN in ~/.ken/.env): the "main" account. Nothing moves,
so an install with one account behaves exactly as before. Each account added after it gets a folder of its own:

    ~/.ken/accounts/claude/<id>/token         the sign-in token, readable only by the owner (0600)
    ~/.ken/accounts/claude/<id>/account.json  {"label": ..., "added": ..., "limited_until": ...}

`main` has a folder too once it is renamed or hits a limit, with no token in it. ~/.ken/accounts/claude/current names
the account in use. A session runs on an account by getting that account's token as CLAUDE_CODE_OAUTH_TOKEN in its own
process environment (`env`); Claude Code's config folder stays shared, so a chat carries on in the same conversation
after a move to another account.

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
                 "limited_until": self.limited_until(a) or None} for a in self.ids()]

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

    def add(self, label: str, token: str) -> dict:
        """Keep another sign-in in a folder of its own. The same token twice is the same account."""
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
        if label and self.find(label):
            raise ValueError("Another account already has that name.")
        aid = uuid.uuid4().hex[:8]
        d = self.root / aid
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        fd = os.open(d / "token", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token + "\n")
        self._save_meta(aid, label=label or f"Account {len(self.ids())}", added=time.time())
        log.info("added a Claude account (%s)", aid)
        return next(a for a in self.list() if a["id"] == aid)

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
        return [a for a in self.ids() if not self.limited_until(a, now)]

    def next_after(self, aid: str, now: float | None = None) -> str | None:
        """The next account that isn't known to be at its limit, going round from `aid`; None when all are."""
        ids = self.ids()
        if aid in ids:
            i = ids.index(aid)
            ids = ids[i + 1:] + ids[:i]
        for a in ids:
            if a != aid and not self.limited_until(a, now):
                return a
        return None

    def earliest_reset(self, now: float | None = None) -> float:
        """When the first of the limited accounts opens again (0: none is limited)."""
        times = [t for a in self.ids() if (t := self.limited_until(a, now))]
        return min(times) if times else 0.0


class _quiet:
    def __enter__(self):
        return self

    def __exit__(self, kind, e, tb):
        return kind is not None and issubclass(kind, OSError)
