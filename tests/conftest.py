"""Tests always get a throwaway Ken home.

Run from inside a live Ken (its shell has KEN_HOME set), setdefault kept the real home, and
the phone and job tests wiped its .env, jobs and setup. Loaded before any test imports bot.
"""
import os
import tempfile

os.environ["KEN_HOME"] = tempfile.mkdtemp(prefix="ken-test-")
for name in ("WORKSPACE", "TELEGRAM_BOT_TOKEN", "ALLOWED_USER_ID", "TELEGRAM_OWNER", "KEN_WEB_PORT",
             "KEN_OWN_LOGIN_ONLY", "KEN_POSTHOG_KEY", "KEN_ANALYTICS_ID", "CLAUDE_MODEL", "KEN_BRAIN", "CODEX_MODEL", "KEN_CODEX_HOME", "CODEX_BIN"):
    os.environ.pop(name, None)
os.environ["KEN_CHROME_ALLOW"] = "0"  # tests never press a button in the real Chrome on this computer, nor reach for it at start
os.environ["KEN_CRASH_REPORTS"] = os.environ["KEN_USAGE_STATS"] = "0"  # tests never send anything to the real PostHog project
os.environ["KEN_VOICE_MLX"] = "0"  # nor load a real model onto this Mac's GPU; the tests that cover it fake one

# Tests never read the macOS Keychain. bot.get_oauth_token falls back to `security find-generic-password` for Claude
# Code's login, and each new test Python asked the owner's Mac for keychain access (a pop-up per run).
import subprocess  # noqa: E402

_run = subprocess.run


def _no_keychain(args, *a, **k):
    if isinstance(args, (list, tuple)) and args and str(args[0]) == "security":
        raise FileNotFoundError("tests never read the macOS keychain")
    return _run(args, *a, **k)


subprocess.run = _no_keychain

# Tests never look at this computer's USB: a real Ken stick plugged in must not be found, opened or written to.
os.environ["KEN_STICK_USB"] = "off"

# Tests never download anything: an engine update made in a test gets empty stand-ins for the libraries the released
# app lacks, where desktop/engine_package.py would fetch the real ones.
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
import engine_package  # noqa: E402


def _stand_ins(lines, into):
    for module in engine_package.imports():
        if module not in engine_package.BASE["modules"]:
            (into / module.replace(".", "/")).mkdir(parents=True, exist_ok=True)
            (into / module.replace(".", "/") / "__init__.py").write_text("")


engine_package.fetch = _stand_ins
