"""First-run setup without a terminal: connect Claude, report voice readiness.

Connecting runs the same `claude setup-token` the installer runs, in a
pseudo-terminal: the CLI opens the browser and the user approves. Usually the
browser hands the sign-in straight back to the CLI; if Claude shows a code
instead, the user pastes it. Either way the long-lived token lands in ~/.ken/.env.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import struct
import time
from pathlib import Path
from typing import Callable

import runtimes

log = logging.getLogger("ken")

CURSOR_RIGHT = re.compile(r"\x1b\[(\d*)C")  # how the CLI draws spaces
# Colours and cursor moves, links (ended by BEL or by ESC \\), and character-set switches like ESC ( B.
ANSI = re.compile(r"\x1b\[[0-9;?<>=]*[a-zA-Z~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-Za-z]|\x1b[=>]")
AUTH_URL = re.compile(r"https://(?:claude\.com|claude\.ai|platform\.claude\.com)/\S*oauth\S*")
# How the CLI opens the browser (it runs $BROWSER with the link): note the link for the app, then open it on a Mac,
# or on Linux only with a screen. Never with $BROWSER still set: Linux's open and xdg-open hand the link to $BROWSER,
# which is this script again, so each copy started another until the computer fell over and restarted (every Ken in
# the cloud, every time someone pressed Connect Claude).
OPENER = """#!/bin/sh
printf %s "$1" > "$0.url"
unset BROWSER
if [ "$(uname)" = Darwin ]; then exec open "$1"; fi
if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && command -v xdg-open >/dev/null; then exec xdg-open "$1"; fi
exit 0
"""
# The CLI draws its screen with terminal codes; a stray one can eat the "o" (seen as "sk-ant-at01-…"), so accept that
# and put it back (_token).
TOKEN = re.compile(r"sk-ant-o?at\d{2}-[A-Za-z0-9_-]{40,}")
# The CLI's output arrives in pieces: a token is only whole once something follows it (or the CLI has finished).
# Taking it earlier saved half a token, which Anthropic refused on the first message ("401 authentication_failed").
TOKEN_DONE = re.compile(r"sk-ant-o?at\d{2}-[A-Za-z0-9_-]{40,}(?=[^A-Za-z0-9_-])")
CLAUDE_API_KEY = re.compile(r"^sk-ant-api[A-Za-z0-9_-]{20,}$")
OPENAI_API_KEY = re.compile(r"^sk-[A-Za-z0-9_-]{20,}$")
# AI a hosting plan includes: the host runs an Anthropic-compatible endpoint (KEN_INCLUDED_AI_URL) that holds the
# real key and meters each person's spend; this computer only gets a token for it (KEN_INCLUDED_AI_TOKEN), so no
# provider key is ever here. The person's own Claude sign-in or key always comes first.
# What the CLI prints when the sign-in goes wrong, e.g. "OAuth error: …" or "Failed to exchange authorization code…".
FAILED = re.compile(r"(?im)^.*\b(error|failed|denied|not allowed|not permitted|invalid|expired)\b.*$")
# Whisper download sizes in MB, for a progress bar while the voice model arrives.
WHISPER_MB = {"tiny": 75, "base": 145, "small": 484, "medium": 1530, "large-v3": 3100}


def claude_cli() -> str:
    """The Claude CLI that ships with the Agent SDK, else one on PATH."""
    try:
        import claude_agent_sdk

        for name in ("claude", "claude.exe"):
            bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / name
            if bundled.exists():
                return str(bundled)
    except ImportError:
        pass
    return shutil.which("claude") or "claude"


def codex_signed_in() -> bool:
    """Ken's own Codex login (or an API key) is there."""
    home = os.environ.get("KEN_CODEX_HOME")
    return bool(os.environ.get("OPENAI_API_KEY") or (home and (Path(home) / "auth.json").exists()))


def save_env(env_file: Path, key: str, value: str) -> None:
    """Set KEY=value in the .env file (and this process), keeping other lines."""
    lines = env_file.read_text().splitlines() if env_file.exists() else []
    lines = [l for l in lines if not l.startswith(key + "=")] + [f"{key}={value}"]
    env_file.write_text("\n".join(lines) + "\n")
    env_file.chmod(0o600)
    os.environ[key] = value


def drop_env(env_file: Path, key: str) -> None:
    """Remove KEY from the .env file (and this process)."""
    if env_file.exists():
        env_file.write_text("".join(l + "\n" for l in env_file.read_text().splitlines() if not l.startswith(key + "=")))
    os.environ.pop(key, None)


def voice_installed() -> bool:
    """Voice notes need the local transcription model; a computer can be set up without it (KEN_VOICE=0)."""
    import importlib.util

    return os.environ.get("KEN_VOICE") != "0" and importlib.util.find_spec("faster_whisper") is not None


def included_ai_key() -> str:
    if not os.environ.get("KEN_INCLUDED_AI_URL", "").startswith("https://"):
        return ""
    return os.environ.get("KEN_INCLUDED_AI_TOKEN", "").strip()


def included_ai_in_use() -> bool:
    key = included_ai_key()
    return bool(key) and os.environ.get("ANTHROPIC_AUTH_TOKEN") == key


def included_ai_model() -> str:
    """The model the plan's included AI runs on, if the host set one."""
    return os.environ.get("KEN_INCLUDED_AI_MODEL", "").strip()


def own_claude() -> bool:
    return bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY"))


_MAC_LOGIN: dict = {}  # the Mac's own Claude Code login, read again only when its file changes


def _mac_claude_account() -> str:
    """Which account this Mac's own Claude Code is signed in to (its id, which stays when the sign-in is renewed)."""
    path = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()) / ".claude.json"
    try:
        stamp = path.stat().st_mtime
        if _MAC_LOGIN.get("at") != (str(path), stamp):
            found = (json.loads(path.read_text()).get("oauthAccount") or {}).get("accountUuid") or ""
            _MAC_LOGIN.update(at=(str(path), stamp), account=str(found))
        return _MAC_LOGIN["account"]
    except (OSError, ValueError, AttributeError):
        return ""


def account(backend: str) -> str:
    """A short fingerprint of the login a backend's AI runs on right now, never the login itself ("" when there is
    none, or it can't be told). An AI session is handed its login once, when it starts, so one that began before they
    switched accounts is still on the old one: a job compares this with what it started on to tell the old account's
    limit from one that is theirs now (engine._pause_run), and usage readings are kept for one account (usage.py)."""
    if backend == "codex":
        parts = [os.environ.get("OPENAI_API_KEY", "")]
        if not parts[0] and (home := os.environ.get("KEN_CODEX_HOME")):
            try:
                auth = json.loads((Path(home) / "auth.json").read_text())
                parts.append(str((auth.get("tokens") or {}).get("account_id") or auth.get("OPENAI_API_KEY") or ""))
            except (OSError, ValueError, AttributeError):
                pass
    elif os.environ.get("ANTHROPIC_AUTH_TOKEN"):  # Ken AI credits, whatever sign-in of their own is saved beside them
        parts = [os.environ.get("ANTHROPIC_BASE_URL", ""), os.environ["ANTHROPIC_AUTH_TOKEN"]]
    else:
        parts = [os.environ.get("ANTHROPIC_API_KEY", ""), os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")]
        if not any(parts) and not os.environ.get("KEN_OWN_LOGIN_ONLY"):
            parts.append(_mac_claude_account())
    if not any(parts):
        return ""
    return backend + ":" + hashlib.sha256("\0".join(parts).encode()).hexdigest()[:12]


def use_included_ai() -> bool:
    """Point Claude Code at the plan's included AI when the person hasn't connected their own Claude, or picked Ken AI
    credits in Settings → AI (KEN_USE_CREDITS: their own sign-in stays saved), and back off it otherwise. Returns
    whether the included AI is in use. KEN_USE_CREDITS=0: their own Claude stopped working and was forgotten; Ken AI
    credits wait until they pick them (or connect again), never by themselves."""
    # KEN_CREDITS_FOR_NOW: Ken switched for them while their own plan is at its limit (engine.py), until it resets.
    own = own_claude() and "1" not in (os.environ.get("KEN_USE_CREDITS"), os.environ.get("KEN_CREDITS_FOR_NOW"))
    key = included_ai_key()
    if key and not own and os.environ.get("KEN_USE_CREDITS") != "0":
        os.environ["ANTHROPIC_BASE_URL"] = os.environ["KEN_INCLUDED_AI_URL"].rstrip("/")
        os.environ["ANTHROPIC_AUTH_TOKEN"] = key
        return True
    if key and os.environ.get("ANTHROPIC_AUTH_TOKEN") == key:
        os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
        os.environ.pop("ANTHROPIC_BASE_URL", None)
    return False


async def check_claude(token: str = "", api_key: str = "") -> str:
    """Ask Anthropic whether a token or key works (listing models is free). Returns a problem in plain words,
    or "" when it works or Anthropic can't be reached (the next message will say)."""
    import httpx

    headers = {"anthropic-version": "2023-06-01"}
    if api_key:
        headers["x-api-key"] = api_key
    else:
        headers.update({"Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20"})
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get("https://api.anthropic.com/v1/models", params={"limit": 1}, headers=headers)
    except httpx.HTTPError:
        return ""
    if r.status_code in (401, 403):
        return "Claude didn’t accept that. Check you copied all of it and try again."
    return ""


class Onboarding:
    def __init__(self, home: Path, connected: Callable[[], bool], on_connected: Callable, voice_ready: Callable[[], bool]) -> None:
        self.env_file = home / ".env"
        self.setup_file = home / "setup.json"
        self.connected = connected
        self.on_connected = on_connected
        self.voice_ready = voice_ready
        self.pid: int | None = None
        self.fd: int | None = None
        self.output = ""
        self.exited = False
        self.started = 0.0
        self.watch: asyncio.Task | None = None
        self.saved = ""
        self.error = ""

    @property
    def active(self) -> bool:
        """A sign-in is under way: the app must not restart the engine (e.g. to update) now."""
        return self.pid is not None and not self.exited and time.time() - self.started < 1800

    def status(self) -> dict:
        included = use_included_ai()
        # Reconnecting replaces the saved sign-in (often a dead one): until the new one is in, the page must wait for it
        # and show the box for the code, not see the old one and close. Ken keeps working on the old one meanwhile.
        connected = self.connected() and not (self.active and not included)
        return {"claude": connected, "connected": connected, "backend": "claude",
                **({"renewing": True} if self.active and self.connected() and not included else {}),
                # Picked Ken AI credits while their own Claude stays connected: it still shows as theirs, not in use.
                **({"use_credits": True} if included and own_claude() else {}),
                # Always said, on or off: the switch in Settings shows only when Ken reports it (it hid while off).
                "auto_credits": os.environ.get("KEN_AUTO_CREDITS") != "0",
                # Their own Claude stopped working: nothing in use until they connect again or pick Ken AI credits.
                **({"credits_off": True} if os.environ.get("KEN_USE_CREDITS") == "0" and included_ai_key() else {}),
                "how": ("key" if os.environ.get("ANTHROPIC_API_KEY") else "account") if own_claude()
                       else "included" if included else "account" if self.connected() else "",
                "phone": self.phone_step(), "voice": self.voice_status(), **({"error": self.error} if self.error else {})}

    # The second fixed step: Ken on your phone, which they can skip. "unset" until done or skipped.
    def _setup(self) -> dict:
        try:
            data = json.loads(self.setup_file.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def phone_step(self) -> str:
        if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("ALLOWED_USER_ID"):
            return "done"  # paired, perhaps before this step existed
        if os.environ.get("KEN_PLATFORM"):
            return "declined"  # Ken in the cloud is used in the browser; no phone step
        return self._setup().get("phone", "unset")

    # A brand-new Ken in the cloud asks first how it should think (BrainOnboarding.ask_ai): "credits", "claude" or
    # "codex", kept here so it's asked once. Switching later is Settings → AI.
    def ai_choice(self) -> str:
        return str(self._setup().get("ai") or "")

    def choose_ai(self, ai: str) -> None:
        data = self._setup()
        data["ai"] = ai
        self.setup_file.parent.mkdir(parents=True, exist_ok=True)
        self.setup_file.write_text(json.dumps(data, indent=1) + "\n")

    def skip_phone(self) -> dict:
        data = self._setup()
        data["phone"] = "declined"  # Settings, Phone still works any time
        self.setup_file.write_text(json.dumps(data, indent=1) + "\n")
        return self.status()

    def voice_status(self) -> dict:
        if not voice_installed():
            from voice import cloud
            # Transcribed by the host (a Ken in the cloud): ready at once. Otherwise nothing to get ready.
            return {"state": "ready" if cloud() else "off"}
        if self.voice_ready():
            return {"state": "ready"}
        from voice import model_folder

        cache, total = model_folder()  # the Apple GPU model on a Mac that will use it, else faster-whisper's
        got = sum(f.stat().st_size for f in cache.rglob("*") if f.is_file()) if cache.exists() else 0
        return {"state": "downloading", "progress": min(0.99, got / (total * 1e6)) if total else None}

    # ------------------------------------------------------------------ Claude

    async def start(self) -> dict:
        """Start `claude setup-token`; it opens the browser. Returns the sign-in URL as a fallback."""
        import fcntl  # Mac and Linux only, like the app that uses this
        import pty
        import termios

        self.stop()
        self.error = ""
        await runtimes.ensure("claude")
        # The CLI opens the browser through this, so Ken learns the link it opened: that one finishes
        # the sign-in by itself, unlike the code-to-paste link the CLI prints for other computers.
        opener = self.env_file.parent / "signin-browser"
        opener.write_text(OPENER)
        opener.chmod(0o700)
        Path(str(opener) + ".url").unlink(missing_ok=True)
        pid, fd = pty.fork()
        if pid == 0:
            os.environ["BROWSER"] = str(opener)
            os.execv(claude_cli(), [claude_cli(), "setup-token"])
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 1000, 0, 0))  # wide: URL on one line
        os.set_blocking(fd, False)
        self.pid, self.fd, self.output, self.exited = pid, fd, "", False
        self.started = time.time()
        asyncio.get_running_loop().add_reader(fd, self._read)
        url = await self._wait_for(AUTH_URL, 30)
        if not url:
            self.stop()
            self._failed("Couldn’t open Claude sign-in. Try again.", "no sign-in link")
            raise RuntimeError(self.error)
        self.watch = asyncio.create_task(self._watch())
        try:
            opened = Path(str(opener) + ".url").read_text().strip()
        except OSError:
            opened = ""
        return {"url": url, **({"browser_url": opened} if opened else {})}

    async def _watch(self) -> None:
        """Approving in the browser usually finishes the sign-in with no code to paste: save the token the CLI prints.
        If Claude says no instead, or the CLI stops, say so on screen rather than waiting forever."""
        for _ in range(1800 * 5):
            if token := self._whole_token():
                await self._save(token)
                break
            if problem := FAILED.search(self.output):
                said = re.sub(r"\s*Press Enter.*$", "", problem.group(0)).strip()
                self._failed("Claude said: " + said, said)
                break
            if self.exited:
                self._failed("The Claude sign-in stopped before it finished. Try again.", "cli exited")
                break
            await asyncio.sleep(0.2)
        else:
            self._failed("The Claude sign-in timed out. Try again.", "timed out")
        self.stop()

    def _failed(self, message: str, reason: str) -> None:
        """Show why on screen, and count it (no account details) so a broken sign-in shows up in Ken's reports."""
        if "subscription" in message.lower():
            message = "Ken needs a Claude Pro or Max plan. " + message
        self.error = message
        log.warning("Claude sign-in failed: %s", reason)
        import crash
        crash.track("connect_failed", tool="claude", reason=reason)

    def _whole_token(self) -> str:
        """The token the CLI printed, once all of it is there."""
        found = TOKEN_DONE.search(self.output) or (TOKEN.search(self.output) if self.exited else None)
        return found.group(0) if found else ""

    async def _save(self, token: str) -> bool:
        """Saves their Claude sign-in once Anthropic says it works; a refused one is never saved (the screen says so,
        rather than their first message failing). False when it wasn't saved."""
        token = re.sub(r"^sk-ant-at", "sk-ant-oat", token)  # a terminal code ate the "o" (see TOKEN)
        if token == self.saved:  # the browser and a pasted code can both deliver it
            return True
        if problem := await check_claude(token=token):
            self._failed(problem, "token refused")
            return False
        self.saved = token
        save_env(self.env_file, "CLAUDE_CODE_OAUTH_TOKEN", token)
        drop_env(self.env_file, "KEN_USE_CREDITS")  # connecting their own Claude is choosing it
        use_included_ai()  # their own Claude now comes first
        try:
            await self.on_connected()  # the token is saved either way
        except Exception:
            log.exception("post-connect refresh failed")
        return True

    async def save_token(self, token: str) -> dict:
        """A token made with `claude setup-token` on any computer (the sign-in here needs a browser on this one)."""
        found = TOKEN.search(token.strip())
        if not found:
            raise ValueError("That isn’t a Claude token. It starts with sk-ant-oat.")
        if problem := await check_claude(token=found.group(0)):
            raise ValueError(problem)
        self.stop()
        self.error = ""
        await self._save(found.group(0))
        return self.status()

    async def save_api_key(self, key: str) -> dict:
        key = key.strip()
        if not CLAUDE_API_KEY.match(key):
            raise ValueError("That isn’t an Anthropic API key. It starts with sk-ant-api.")
        if problem := await check_claude(api_key=key):
            raise ValueError(problem)
        self.error = ""
        save_env(self.env_file, "ANTHROPIC_API_KEY", key)
        drop_env(self.env_file, "KEN_USE_CREDITS")
        use_included_ai()
        try:
            await self.on_connected()
        except Exception:
            log.exception("post-connect refresh failed")
        return self.status()

    def keep_going_on_credits(self, on: bool) -> dict:
        """Settings → AI: when their own Claude or ChatGPT hits its limit, carry on with Ken AI credits until it resets
        (KEN_AUTO_CREDITS=0 when they turn it off; on otherwise)."""
        if on and not included_ai_key():
            raise ValueError("Ken AI credits aren't part of this plan.")
        if on:
            drop_env(self.env_file, "KEN_AUTO_CREDITS")
        else:
            save_env(self.env_file, "KEN_AUTO_CREDITS", "0")
        return self.status()

    async def use_credits(self, on: bool) -> dict:
        """Settings → AI: Ken AI credits as the AI in use (on), or their own Claude again (off). Nothing is signed out."""
        if on and not included_ai_key():
            raise ValueError("Ken AI credits aren't part of this plan.")
        if on:
            save_env(self.env_file, "KEN_USE_CREDITS", "1")
        else:
            drop_env(self.env_file, "KEN_USE_CREDITS")
        use_included_ai()
        try:
            await self.on_connected()  # open chats reopen on the AI now in use
        except Exception:
            log.exception("refresh after switching AI failed")
        return self.status()

    async def disconnect(self, hold_credits: bool = False) -> dict:
        """Forget the Claude sign-in or key Ken saved (an included plan's AI takes over again, if there is one).
        `hold_credits`: it stopped working, they didn't choose this, so Ken AI credits wait until they pick them."""
        self.stop()
        self.saved = self.error = ""
        drop_env(self.env_file, "CLAUDE_CODE_OAUTH_TOKEN")
        drop_env(self.env_file, "ANTHROPIC_API_KEY")
        if hold_credits and included_ai_key():
            save_env(self.env_file, "KEN_USE_CREDITS", "0")
        else:
            drop_env(self.env_file, "KEN_USE_CREDITS")
        use_included_ai()
        try:
            await self.on_connected()
        except Exception:
            log.exception("post-disconnect refresh failed")
        return self.status()

    async def forget_if_dead(self) -> bool:
        """Claude turned Ken away: if Anthropic says the saved sign-in no longer works, forget it, so the person sees
        "Not connected" with a plain Connect. Ken AI credits don't take over by themselves: they pick them in Settings
        → AI. A network blip or a working sign-in changes nothing. Returns whether it was forgotten."""
        token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
        key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not (token or key) or self.active or not await check_claude(token=token, api_key=key if not token else ""):
            return False
        log.warning("Claude sign-in no longer works; forgetting it")
        import crash
        crash.track("claude_signin_dead")
        await self.disconnect(hold_credits=True)
        return True

    async def submit(self, code: str) -> dict:
        """Give the CLI the code from the browser; save the token it prints.

        If the sign-in has gone away (the CLI exited, or was never started),
        open a fresh one instead of failing: the user approves and pastes again."""
        # Their own Claude is already in (the browser finished the sign-in). Ken AI credits don't count: someone on them
        # pasting a code is connecting their own account, so the code must go through.
        if self.connected() and not use_included_ai() and not self.active:
            return self.status()
        self.error = ""
        try:
            if self.fd is None or self.exited:
                raise OSError("sign-in not running")
            before = len(self.output)
            # Typed, then Enter, like a person: a long code and Enter arriving together reads as a paste, and an Enter
            # inside a paste doesn't submit, so the CLI would sit there with the code in its box.
            os.write(self.fd, code.strip().encode())
            await asyncio.sleep(0.5)
            os.write(self.fd, b"\r")
        except OSError:
            return {**await self.start(), "error": "That sign-in had expired, so a new one just opened. Approve it, then paste the new code."}
        # The CLI answers a code within seconds: the token, or an error such as "OAuth error: … 400". Say which at once.
        token, problem = "", ""
        for _ in range(60 * 5):
            if found := self._whole_token():
                token = found
                break
            if match := FAILED.search(self.output[before:]):
                problem = re.sub(r"\s*Press Enter.*$", "", match.group(0)).strip()
                break
            if self.exited:
                token = self._whole_token()  # all it printed is in: a token at the very end counts
                break
            await asyncio.sleep(0.2)
        self.stop()
        if problem:
            self._failed(f"Claude didn’t accept that code ({problem}). Connect again and paste the new code.", problem)
            raise RuntimeError(self.error)
        if not token:
            # Keep what the CLI said (no token in it, or we'd have it) so a sign-in that breaks can be looked at.
            tail = re.sub(r"sk-ant-\S+", "sk-ant-…", re.sub(r"\s+", " ", self.output[before:]))[-600:]  # never keep a token
            log.warning("Claude sign-in: no token after the code (exited=%s): %s", self.exited, tail)
            try:
                (self.env_file.parent / "signin-last.txt").write_text(f"exited={self.exited}\n{tail}\n")
            except OSError:
                pass
            raise RuntimeError("That code didn’t work. Connect again and paste the new code.")
        if not await self._save(token):
            raise RuntimeError(self.error)
        return self.status()

    def _read(self) -> None:
        try:
            chunk = os.read(self.fd, 65536)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        if not chunk:  # the CLI exited
            asyncio.get_running_loop().remove_reader(self.fd)
            self.exited = True
            return
        text = CURSOR_RIGHT.sub(lambda m: " " * int(m.group(1) or 1), chunk.decode(errors="replace"))
        self.output = (self.output + ANSI.sub("", text))[-20000:]

    async def _wait_for(self, pattern: re.Pattern, seconds: float) -> str:
        for _ in range(int(seconds * 5)):
            if match := pattern.search(self.output):
                return match.group(0)
            if self.exited:
                break
            await asyncio.sleep(0.2)
        return ""

    def stop(self) -> None:
        if self.watch and self.watch is not asyncio.current_task():
            self.watch.cancel()
        self.watch = None
        if self.pid:
            try:
                os.kill(self.pid, 9)
                os.waitpid(self.pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
        if self.fd is not None:
            try:
                asyncio.get_running_loop().remove_reader(self.fd)
            except RuntimeError:
                pass
            try:
                os.close(self.fd)
            except OSError:
                pass
        self.pid = self.fd = None


class CodexOnboarding(Onboarding):
    """Use Codex's account API; tokens stay in Codex's own credential store."""

    def __init__(self, home, on_connected, voice_ready):
        self._connected = False
        super().__init__(home, lambda: self._connected, on_connected, voice_ready)
        self.client = self.login = None
        self.error = ""

    @property
    def active(self):
        return self.watch is not None and not self.watch.done()

    def status(self):
        return {"connected": self._connected, "backend": "codex", "phone": self.phone_step(),
                "voice": self.voice_status(), **({"error": self.error} if self.error else {})}

    async def refresh(self):
        from codex_brain import codex_client

        if runtimes.missing("codex"):
            # The Mac app gets Codex when it's first needed. Signed in before: it's coming (update()).
            self._connected, self.error = codex_signed_in(), ""
            return
        try:
            async with codex_client() as client:
                account = await client.account()
                self._connected = bool(os.environ.get("OPENAI_API_KEY") or account.account or not account.requires_openai_auth)
            self.error = ""
        except Exception as exc:
            self._connected = False
            self.error = f"Could not connect to Codex: {exc}"
            log.warning("Codex account check failed: %s", exc)

    async def start(self):
        from codex_brain import codex_client

        self.stop()
        await runtimes.ensure("codex")
        await self.refresh()
        if self._connected:
            await self.on_connected()
            return self.status()
        self.client = codex_client()
        # The browser sign-in hands back to a server on this computer, so it only works where the browser is.
        # Ken in the cloud signs in with a code instead: open a page anywhere, type the code shown.
        remote = bool(os.environ.get("KEN_PLATFORM"))
        try:
            self.login = await (self.client.login_chatgpt_device_code() if remote else self.client.login_chatgpt())
        except BaseException:
            await self.client.close()
            self.client = None
            raise
        self.error = ""
        self.watch = asyncio.create_task(self._watch_login(self.client, self.login))
        if remote:
            return {"url": self.login.verification_url, "code": self.login.user_code, "backend": "codex"}
        return {"url": self.login.auth_url, "backend": "codex"}

    async def save_api_key(self, key):
        key = key.strip()
        if not OPENAI_API_KEY.match(key) or key.startswith("sk-ant-"):
            raise ValueError("That isn’t an OpenAI API key. It starts with sk-.")
        self.stop()
        save_env(self.env_file, "OPENAI_API_KEY", key)
        await self.refresh()
        try:
            await self.on_connected()
        except Exception:
            log.exception("post-connect refresh failed")
        return self.status()

    async def disconnect(self):
        self.stop()
        drop_env(self.env_file, "OPENAI_API_KEY")
        from codex_brain import codex_client

        try:
            async with codex_client() as client:
                await client._client.account_logout()
        except Exception as exc:
            log.warning("Codex sign-out failed: %s", exc)
        await self.refresh()
        try:
            await self.on_connected()
        except Exception:
            log.exception("post-disconnect refresh failed")
        return self.status()

    async def _watch_login(self, client, login):
        try:
            result = await login.wait()
            if not result.success:
                raise RuntimeError(result.error or "Codex sign-in failed. Try again.")
            self._connected = True
            await self.on_connected()
        except asyncio.CancelledError:
            try:
                await login.cancel()
            except Exception:
                pass
            raise
        except Exception as exc:
            self.error = str(exc)
        finally:
            await client.close()

    async def submit(self, code):
        raise RuntimeError("Complete Codex sign-in in your browser; no code needs to be pasted here.")

    def stop(self):
        if self.watch and not self.watch.done():
            self.watch.cancel()
        self.watch = None


AI_CHOICES = ("credits", "claude", "codex")


class BrainOnboarding:
    """Both accounts stay connected; each chat chooses its own runtime."""

    def __init__(self, providers, backend, fresh=lambda: False):
        self.providers, self.backend = providers, backend
        self.fresh = fresh  # a brand-new Ken: it hasn't said its first words yet

    def own_connected(self) -> bool:
        """Their own Claude or ChatGPT is in (Ken AI credits don't count)."""
        own_claude = bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY"))
        codex = self.providers.get("codex")
        return own_claude or bool(codex and codex.status().get("connected"))

    def ask_ai(self) -> bool:
        """A brand-new Ken in the cloud that could start on Ken AI credits asks first how it should think (their
        Claude, their ChatGPT, or the credits), so someone with a subscription doesn't spend the credits by accident.
        Until they choose, Ken doesn't speak first. Asked once; never on the Mac (no credits there)."""
        return (bool(os.environ.get("KEN_PLATFORM")) and bool(included_ai_key()) and self.fresh()
                and not self.providers["claude"].ai_choice() and not self.own_connected())

    def choose_ai(self, ai: str) -> dict:
        if ai not in AI_CHOICES:
            raise ValueError("Choose Claude, ChatGPT or Ken AI credits.")
        self.providers["claude"].choose_ai(ai)
        return self.status()

    def _chose(self, backend) -> None:
        """Connecting their own account on the first screen is the choice too."""
        name, claude = self.backend() if backend is None else backend, self.providers["claude"]
        if hasattr(claude, "ai_choice") and not claude.ai_choice() and self.provider(name).status().get("connected") and self.own_connected():
            claude.choose_ai(name)

    def provider(self, backend):
        try:
            return self.providers[self.backend() if backend is None else backend]
        except (KeyError, TypeError):
            raise ValueError("Choose Claude or Codex.") from None

    @property
    def active(self):
        return any(p.active for p in self.providers.values())

    def status(self):
        providers = {name: p.status() for name, p in self.providers.items()}
        return {"providers": providers, "backend": self.backend(),
                "connected": any(p["connected"] or p.get("renewing") for p in providers.values()), "ask_ai": self.ask_ai(),
                "phone": self.phone_step(), "voice": self.providers["claude"].voice_status(),
                "runtimes": runtimes.status()}

    def phone_step(self):
        return self.providers["claude"].phone_step()

    def skip_phone(self):
        self.providers["claude"].skip_phone()
        return self.status()

    async def start(self, backend=None):
        result = await self.provider(backend).start()
        return {**result, **self.status()}

    async def submit(self, code, backend=None):
        # A sign-in that had gone away (the computer restarted, say) answers with a fresh link and why: pass both on,
        # or the page hears only "not connected" and nothing happens.
        result = await self.provider(backend).submit(code) or {}
        self._chose(backend)
        return {**self.status(), **{k: result[k] for k in ("url", "browser_url", "code", "error") if result.get(k)}}

    async def save_token(self, token):
        await self.providers["claude"].save_token(token)
        self._chose("claude")
        return self.status()

    async def save_api_key(self, key, backend=None):
        await self.provider(backend).save_api_key(key)
        self._chose(backend)
        return self.status()

    async def disconnect(self, backend=None):
        await self.provider(backend).disconnect()
        return self.status()

    async def use_credits(self, on: bool):
        await self.providers["claude"].use_credits(on)
        return self.status()

    def keep_going_on_credits(self, on: bool):
        self.providers["claude"].keep_going_on_credits(on)
        return self.status()

    def stop(self):
        for provider in self.providers.values():
            provider.stop()
