"""A chat's command that runs long carries on by itself and the chat is told when it ends (held.py, brains.held_hooks,
engine._watch_held): the chat stays free without the AI having to remember to hand long work off."""
import asyncio
import base64
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import brains  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="held.py runs commands with bash")
from test_engine import engine  # noqa: E402,F401


def held(tmp: Path, command: str, after: float = 1.0):
    return subprocess.run([sys.executable, str(ROOT / "held.py"), str(tmp), "brand", str(after), base64.b64encode(command.encode()).decode()],
                          capture_output=True, text=True, timeout=30)


def test_a_quick_command_runs_as_if_directly(tmp_path):
    r = held(tmp_path, "echo hi; echo oops >&2; exit 3")
    assert r.returncode == 3 and r.stdout == "hi\noops\n"
    assert list(tmp_path.iterdir()) == []  # nothing left behind


def test_a_long_command_carries_on_and_leaves_a_note(tmp_path):
    started = time.monotonic()
    r = held(tmp_path, f"echo starting; sleep 2; echo done > {tmp_path}/finished.txt", after=0.5)
    assert r.returncode == 0 and time.monotonic() - started < 2  # the chat got its answer before the command ended
    assert "starting" in r.stdout and "carries on in the background" in r.stdout
    note = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert note["chat"] == "brand" and note["command"].startswith("echo starting")
    time.sleep(2.5)
    assert Path(note["code"]).read_text().strip() == "0"  # it finished on its own


async def test_the_chat_hears_when_a_held_command_ends(engine, tmp_path):  # noqa: F811
    assert engine.create_agent("Brand")["id"] == "brand"
    told = []

    async def send(pid, text, **kw):
        told.append((pid, kw.get("prompt", "")))
        return True

    engine.send_message = send
    engine.held_dir.mkdir(parents=True, exist_ok=True)
    r = held(engine.held_dir, "sleep 1; echo rendered reel.mp4; exit 0", after=0.2)
    assert r.returncode == 0
    note = next(engine.held_dir.glob("*.json"))
    await engine._held_ended(note)
    assert told == [] and note.exists()  # still running: nothing said yet
    await asyncio.sleep(1.5)
    await engine._held_ended(note)
    (chat, prompt), = told
    assert chat == "brand"  # the chat the command came from
    assert "exit code 0" in prompt and "rendered reel.mp4" in prompt and "Don't run it again" in prompt
    assert list(engine.held_dir.iterdir()) == []


async def test_only_a_chats_commands_are_held():
    hooks = brains.held_hooks({"KEN_HOLD_AFTER": "25", "KEN_HELD_DIR": "/tmp/held", "KEN_CHAT": "brand"})
    hold = hooks["PreToolUse"][0].hooks[0]
    out = await hold({"tool_input": {"command": "npx remotion render", "timeout": 600000}}, "t1", None)
    wrapped = out["hookSpecificOutput"]["updatedInput"]
    assert wrapped["timeout"] == 600000 and "held.py" in wrapped["command"]
    args = shlex.split(wrapped["command"])
    assert args[2:5] == ["/tmp/held", "brand", "25"] and base64.b64decode(args[5]).decode() == "npx remotion render"
    assert brains.held_hooks({"KEN_CHAT": "brand"}) is None  # a background job: commands run as long as they take


async def test_in_the_mac_app_the_command_goes_through_kens_own_program(monkeypatch):
    """The Mac app has no Python: sys.executable is Ken's own program. Handed held.py as a script it started a second
    Ken, which waited forever for the first one to stop, so every command in a chat hung (0.1.39-beta.3)."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "/Applications/Ken.app/Contents/Resources/engine/ken-engine")
    # For now the Mac app doesn't hold a chat's commands at all (see below): this is what it does when it's asked to.
    assert brains.held_hooks({"KEN_HOLD_AFTER": "25", "KEN_HELD_DIR": "/tmp/held", "KEN_CHAT": "brand"}) is None
    monkeypatch.setenv("KEN_HOLD_IN_APP", "1")
    hooks = brains.held_hooks({"KEN_HOLD_AFTER": "25", "KEN_HELD_DIR": "/tmp/held", "KEN_CHAT": "brand"})
    out = await hooks["PreToolUse"][0].hooks[0]({"tool_input": {"command": "echo hi"}}, None, None)
    parts = shlex.split(out["hookSpecificOutput"]["updatedInput"]["command"])
    assert parts[:5] == [sys.executable, "--held", "/tmp/held", "brand", "25"] and base64.b64decode(parts[5]).decode() == "echo hi"
    assert not any(p.endswith(".py") for p in parts)


def test_kens_program_runs_a_held_command_itself_and_never_starts_a_second_ken(tmp_path):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "KEN_HOME": str(tmp_path / "ken")}
    encoded = base64.b64encode(b"echo hi; exit 3").decode()
    r = subprocess.run([sys.executable, str(ROOT / "bot.py"), "--held", str(tmp_path / "held"), "brand", "5", encoded],
                       capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 3 and r.stdout == "hi\n"
    # A script handed to it as if it were Python is refused at once, not answered by starting Ken.
    r = subprocess.run([sys.executable, str(ROOT / "bot.py"), str(ROOT / "held.py"), str(tmp_path / "held"), "brand", "5", encoded],
                       capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 2 and "Nothing was started" in r.stdout
    assert not (tmp_path / "ken").exists()
