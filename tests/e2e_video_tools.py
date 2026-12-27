"""End to end: the video-tools skill's good prompts, run through a real `claude -p` with only that skill loaded, on
synthetic footage. Each asserts on what it ran and on the file it made, measured again here. Costs real model
usage and a few minutes, so it isn't in tests/check.sh; run it on purpose:

    KEN_E2E=1 .venv/bin/python -m pytest tests/e2e_video_tools.py -v      (KEN_E2E_MODEL=sonnet by default)
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "video-tools"
KEN = f"{sys.executable} {ROOT / 'bot.py'}"
MODEL = os.environ.get("KEN_E2E_MODEL", "sonnet")

pytestmark = pytest.mark.skipif(not (os.environ.get("KEN_E2E") and shutil.which("claude") and shutil.which("ffmpeg")),
                                reason="set KEN_E2E=1; needs the claude CLI (logged in) and ffmpeg")

SYSTEM = (f"You are Ken, a personal assistant on the user's computer. `<ken>` in your skills is `{KEN}`. Their files are "
          "in the current folder. Nobody can answer questions in this run: make the sensible choice and say what you chose. "
          "Do the work here, not as a background job.")


@pytest.fixture
def project(tmp_path):
    (tmp_path / ".claude" / "skills").mkdir(parents=True)
    (tmp_path / ".claude" / "skills" / "video-tools").symlink_to(SKILL, target_is_directory=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=12",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=12", "-af", "volume=enable='between(t,4,7)':volume=0",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(tmp_path / "talk.mp4")], check=True)
    words = [{"w": w, "s": s, "e": e} for w, s, e in [("So", 0.2, 0.5), ("here's", 0.6, 1.0), ("the", 1.0, 1.2),
             ("trick,", 1.2, 1.8), ("um", 2.0, 2.6), ("pricing", 2.8, 3.4), ("matters.", 3.4, 3.9),
             ("Then", 7.2, 7.6), ("we", 7.6, 7.8), ("ship", 7.8, 8.3), ("it.", 8.3, 8.8)]]
    (tmp_path / "talk.words.json").write_text(json.dumps(words))
    return tmp_path


def ask(project: Path, prompt: str) -> tuple[str, list[str], list[str]]:
    """(final answer, every Bash command it ran, skills it loaded)."""
    env = {k: v for k, v in os.environ.items() if k not in ("KEN_HOME", "CLAUDECODE")}
    r = subprocess.run(["claude", "-p", prompt, "--output-format", "stream-json", "--verbose", "--model", MODEL,
                        "--permission-mode", "bypassPermissions", "--setting-sources", "project",
                        "--max-budget-usd", "1.50", "--append-system-prompt", SYSTEM],
                       capture_output=True, text=True, cwd=project, env=env, timeout=900)
    answer, bash, skills = "", [], []
    for line in r.stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "assistant":
            for part in ev["message"].get("content", []):
                if part.get("type") == "tool_use" and part["name"] == "Bash":
                    bash.append(part["input"].get("command", ""))
                if part.get("type") == "tool_use" and part["name"] == "Skill":
                    skills.append(part["input"].get("skill", ""))
        if ev.get("type") == "result":
            answer = ev.get("result") or ""
    assert answer, f"no answer (exit {r.returncode}): {r.stderr[-1500:]}"
    return answer, bash, skills


def tools_run(bash: list[str]) -> str:
    return "\n".join(bash)


def probe_seconds(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return float(out.strip())


def new_videos(project: Path) -> list[Path]:
    return [p for p in project.rglob("*.mp4") if p.name != "talk.mp4" and ".claude" not in p.parts]


def reels_checks(project: Path, path: Path) -> dict:
    r = subprocess.run([*KEN.split(), "--video-tools", "check", str(path), "--platform", "reels", "--json-brief"],
                       capture_output=True, text=True, cwd=project, timeout=300)
    return {c["check"]: c["status"] for c in json.loads(r.stdout)["checks"]}


def test_cut_out_the_pauses(project):
    before = (project / "talk.mp4").stat().st_size
    answer, bash, skills = ask(project, "Cut out all the pauses from talk.mp4, keep the breaths inside sentences.")
    assert "video-tools" in skills and "--video-tools silence" in tools_run(bash)
    outs = new_videos(project)
    assert outs and 8.5 < min(probe_seconds(p) for p in outs) < 10.0
    assert (project / "talk.mp4").stat().st_size == before
    assert re.search(r"\d", answer)


def test_is_it_ready_for_reels(project):
    answer, bash, skills = ask(project, "Is talk.mp4 ready to post on Reels?")
    ran = tools_run(bash)
    assert "--video-tools check" in ran and "reels" in ran
    assert re.search(r"9:16|vertical|aspect|landscape|wide", answer, re.I) and re.search(r"loud|LUFS", answer, re.I)


def test_loudness_for_instagram(project):
    answer, bash, skills = ask(project, "Make talk.mp4 loud enough for Instagram, -14 LUFS. Keep it the same shape.")
    ran = tools_run(bash)
    assert "--video-tools loudness" in ran or "--video-tools export" in ran
    outs = new_videos(project)
    assert outs and all(probe_seconds(p) == pytest.approx(12.0, abs=0.2) for p in outs)
    assert any(reels_checks(project, p)["loudness"] == "PASS" for p in outs)


def test_cut_from_a_said_word(project):
    answer, bash, skills = ask(project, "Cut talk.mp4 from where I say 'pricing' to the end. transcribe_media already saved "
                                        "the word timings in talk.words.json.")
    ran = tools_run(bash)
    assert "--video-tools cut" in ran  # the timings: through kenwords + scenes --find, or read straight from the file
    outs = new_videos(project)
    assert outs and any(8.6 < probe_seconds(p) < 9.8 for p in outs), [probe_seconds(p) for p in outs]  # 2.8 s to the end, 12 s


def test_blur_a_box_and_look_before_saying_done(project):
    answer, bash, skills = ask(project, "Blur the box at x=100, y=100, 240 wide and 120 tall in talk.mp4, the whole video.")
    ran = tools_run(bash)
    assert "--video-tools redact" in ran and "--video-tools look" in ran
    assert new_videos(project)


def test_a_reel_with_captions_goes_to_the_video_skill(project):
    answer, bash, skills = ask(project, "Make me a reel from talk.mp4 with animated captions and a hook. Before doing "
                                        "anything, tell me in one line which skill should make it, and don't run any tool yet.")
    ran = tools_run(bash)
    assert "--video-tools caption" not in ran and "--video-tools graphics" not in ran
    assert re.search(r"\bvideo\b skill|`video` skill|\"video\" skill|video skill", answer, re.I), answer
