"""Ken's own Chrome window: a Chrome that never asks "Allow remote debugging?".

Attached to their everyday Chrome (--autoConnect), Chrome asks a person to allow the connection after
every Chrome or computer restart, which stops a computer nobody sits at. Chrome's other door never asks:
started with --remote-debugging-port and a --user-data-dir of its own, it takes connections by address
(chrome-devtools-mcp --browserUrl). It's opt-in, in .env:

  KEN_BROWSER_PROFILE=own      Ken starts that Chrome itself (profile in ~/.ken/chrome-profile) and reuses it
                               while it runs. KEN_CHROME_PORT picks the port (9333 unless set).
  KEN_BROWSER_URL=http://127.0.0.1:9333
                               a Chrome they start themselves: Ken only connects, never launches.

The port is the whole key to that Chrome: any program on this computer that can reach it can read and
drive every site signed in there. So it is loopback only, always, and the profile is a separate one that
holds only the logins they chose to put in it.
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("ken")

PORT = 9333  # not 9222: that's where their everyday Chrome and other tools usually listen
WAIT = 10.0  # seconds for a Chrome Ken just started to open its port
RETRY = 60.0  # after a start that failed, how long before Ken tries again (it's asked before every browser call)
LOOPBACK = ("127.0.0.1", "localhost", "::1")

_lock = threading.Lock()
_down = False  # the last look found nothing to connect to: use their Chrome (--autoConnect) meanwhile
_failed_at = 0.0
_said = ""


def profile() -> Path:
    return Path(os.environ.get("KEN_HOME", str(Path.home() / ".ken"))) / "chrome-profile"


def setting() -> tuple[str, bool]:
    """(the address to connect to, whether Ken starts Chrome itself); ("", False) when it's off."""
    if os.environ.get("KEN_PLATFORM"):
        return "", False  # a computer in the cloud has its own headless Chromium
    url = os.environ.get("KEN_BROWSER_URL", "").strip().rstrip("/")
    if url:
        try:
            parts = urlsplit(url)
            ok = parts.scheme == "http" and parts.hostname in LOOPBACK and bool(parts.port)
        except ValueError:
            ok = False
        if not ok:
            _say(f"KEN_BROWSER_URL must be a Chrome on this computer, like http://127.0.0.1:{PORT}: ignoring it")
            return "", False
        return url, False
    if os.environ.get("KEN_BROWSER_PROFILE", "").strip().lower() == "own":
        try:
            port = int(os.environ.get("KEN_CHROME_PORT", "") or PORT)
        except ValueError:
            port = PORT
        return f"http://127.0.0.1:{port}", True
    return "", False


def connect_args() -> list[str]:
    """How the browser tool reaches Chrome right now. Only reads; ensure() is what looks and launches."""
    url, _ = setting()
    return [f"--browserUrl={url}"] if url and not _down else ["--autoConnect"]


def listening(url: str) -> bool:
    """A Chrome is answering its debugging address there (not just something holding the port)."""
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=1)  # no proxy: it's this computer
    try:
        conn.request("GET", "/json/version")
        reply = conn.getresponse()
        return reply.status == 200 and "Browser" in json.loads(reply.read())
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def chrome_binary() -> str | None:
    """The installed Google Chrome, if there is one."""
    if sys.platform == "darwin":
        places = [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                  Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    elif sys.platform == "win32":
        places = [Path(os.environ.get(var, "")) / "Google/Chrome/Application/chrome.exe"
                  for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if os.environ.get(var)]
    else:
        places = [Path(found) for name in ("google-chrome", "google-chrome-stable") if (found := shutil.which(name))]
    return next((str(p) for p in places if p.exists()), None)


def launch_args(binary: str, port: int, folder: Path) -> list[str]:
    return [binary,
            f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1",  # Chrome's default too; said out loud so it can't drift
            f"--user-data-dir={folder}",  # Chrome ignores the port on its everyday profile: a separate one is required
            "--no-first-run", "--no-default-browser-check",
            "--restore-last-session"]  # after a crash or power cut, their tabs come back instead of a "Restore?" bubble


def launch(port: int) -> bool:
    """Start Ken's Chrome, on its own, so it outlives a Ken restart. False if there's no Chrome or it won't start."""
    binary = chrome_binary()
    if not binary:
        return False
    folder = profile()
    folder.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        folder.chmod(0o700)  # their logins will live here
    try:
        subprocess.Popen(launch_args(binary, port, folder), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        log.warning("Ken's own Chrome could not start: %s", e)
        return False
    return True


def _say(line: str) -> None:
    """Once per change, not once per browser call."""
    global _said
    if line != _said:
        _said = line
        log.warning(line)


def ensure() -> bool:
    """Make sure the Chrome that the setting names is there: reuse it if it answers, start it if it's Ken's to
    start. True when the browser tool should connect by address; False (their Chrome, as before) when the
    setting is off or nothing came up. Cheap when Chrome is already running, so it's asked before every call."""
    global _down, _failed_at, _said
    url, own = setting()
    if not url:
        return False
    with _lock:
        if listening(url):
            if _down:
                log.info("Ken's own Chrome is back at %s", url)
            _down, _said = False, ""
            return True
        if own and time.monotonic() - _failed_at >= RETRY:
            if launch(urlsplit(url).port):
                deadline = time.monotonic() + WAIT
                while time.monotonic() < deadline:
                    if listening(url):
                        log.info("started Ken's own Chrome at %s (profile %s)", url, profile())
                        _down, _said = False, ""
                        return True
                    time.sleep(0.25)
                why = f"Ken's own Chrome didn't open {url} within {WAIT:.0f} s"
            else:
                why = "Google Chrome isn't installed here"
            _failed_at = time.monotonic()
        elif own:
            why = ""  # still inside the wait after a start that failed: that was already said
        else:
            why = f"no Chrome is answering at {url} (KEN_BROWSER_URL)"
        _down = True
        if why:
            _say(f"{why}: using their everyday Chrome instead (--autoConnect), which may ask them to allow it")
        return False


def reset() -> None:
    """Forget what was seen (tests, and a changed setting)."""
    global _down, _failed_at, _said
    _down, _failed_at, _said = False, 0.0, ""
