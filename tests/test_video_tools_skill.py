"""The video-tools skill (kajisho5/ffmpeg-skill, vendored): its SKILL.md says only true things about the tools beside
it, and the tools run through `bot.py --video-tools` on real (synthetic) footage. Needs ffmpeg and ffprobe; the
running half is skipped without them. The `claude -p` checks of the good prompts live in tests/e2e_video_tools.py."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "video-tools"
SCRIPTS = SKILL / "scripts"
TEXT = (SKILL / "SKILL.md").read_text()
KEN = [sys.executable, str(ROOT / "bot.py"), "--video-tools"]
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg and ffprobe")


def section(title: str) -> str:
    m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", TEXT, re.S | re.M)
    assert m, title
    return m.group(1)


def table_rows() -> list[tuple[str, list[str]]]:
    """(ask, [commands in backticks]) for each row of the Ask → tool table."""
    rows = []
    for line in section("Ask → tool").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if line.startswith("| \"") else []
        if len(cells) >= 2:
            rows.append((cells[0], re.findall(r"`([a-z]+ [^`]*)`", "|".join(cells[1:]))))
    return rows


def tool_help(tool: str) -> str:
    return subprocess.run([sys.executable, str(SCRIPTS / f"{tool}.py"), "--help"], capture_output=True, text=True,
                          cwd=SCRIPTS, timeout=60).stdout


# ---------------------------------------------------------------- what the skill says


def test_frontmatter_names_it_and_says_when_to_use_it():
    front = re.match(r"---\nname: (.+)\ndescription: (.+)\n---\n", TEXT)
    assert front and front.group(1) == "video-tools"
    desc = front.group(2)
    assert desc.startswith("'") and desc.endswith("'") and "''" in desc  # a quoted YAML scalar: its ": " can't break it
    assert "Use when" in desc and "video skill" in desc
    try:
        import yaml
    except ImportError:
        return
    meta = yaml.safe_load(TEXT.split("---\n")[1])
    assert meta["name"] == "video-tools" and "platform's" in meta["description"]


def test_credits_upstream_and_keeps_its_mit_license():
    lic = (SKILL / "LICENSE").read_text()
    assert lic.startswith("MIT License") and "kajisho5" in lic
    version = json.loads((SKILL / "package.json").read_text())["version"]
    assert "github.com/kajisho5/ffmpeg-skill" in TEXT and "Shogo Kajiyama" in TEXT and f"v{version}" in TEXT


def test_every_reference_it_names_is_there_and_every_gotcha_anchor_exists():
    named = set(re.findall(r"references/[a-z-]+\.md", TEXT))
    assert len(named) >= 7
    for ref in named:
        assert (SKILL / ref).is_file(), ref
    headings = re.findall(r"^#{2,3} (.+)$", (SKILL / "references" / "gotchas.md").read_text(), re.M)
    slugs = {re.sub(r"[^a-z0-9 -]", "", h.lower()).replace(" ", "-") for h in headings}
    anchors = re.findall(r"`#([a-z-]+)`", section("Things that look right but are wrong"))
    assert len(anchors) >= 6
    assert not set(anchors) - slugs


def test_every_tool_and_flag_in_the_table_is_real():
    rows = table_rows()
    assert len(rows) >= 18
    for ask, commands in rows:
        assert commands, ask
        for cmd in commands:
            tool = cmd.split()[0]
            assert (SCRIPTS / f"{tool}.py").is_file(), (ask, tool)
            helptext = tool_help(tool)
            for flag in re.findall(r"(?<![\w-])(--[a-z][a-z0-9-]*)", cmd):
                assert flag in helptext, (ask, tool, flag)


def test_presets_and_platforms_it_names_exist():
    sys.path.insert(0, str(SCRIPTS))
    try:
        import _platforms
    finally:
        sys.path.remove(str(SCRIPTS))
    for name in re.findall(r"`check [^`]*--platform ([a-z-]+)`", TEXT) + ["reels", "youtube", "tiktok", "shorts", "x", "linkedin", "podcast"]:
        assert name in _platforms.PLATFORM_CHOICES, name
    presets = tool_help("export")
    for name in ["youtube", "reels", "x", "gif", "prores", "dnxhr-hq", "copy"]:
        assert re.search(rf"[{{,]{re.escape(name)}[,}}]", presets), name


def test_it_hands_posts_to_the_video_skill_and_never_installs():
    where = section("Where it sits next to the video skill")
    assert "video skill owns anything made to post" in where and "Never burn captions or graphics" in where
    assert "never install anything" in TEXT
    assert not re.search(r"\b(pip install|npm install|brew install|npx [a-z])", TEXT)
    assert "never retry in a loop" in TEXT
    video = (ROOT / "skills" / "video" / "SKILL.md").read_text()
    assert "`video-tools` skill" in video and "--video-tools" in video


def test_good_prompts_are_six_to_ten_concrete_asks():
    prompts = re.findall(r"^\d+\. \"(.+?)\" → (.+)$", section("Good prompts"), re.M)
    assert 6 <= len(prompts) <= 10
    for ask, does in prompts:
        assert len(ask.split()) >= 5 and "`" in does, ask


def test_vendored_copy_has_no_review_page_and_no_network_calls():
    assert not (SCRIPTS / "_review.py").exists() and not (SCRIPTS / "_review.html").exists()
    for py in SCRIPTS.rglob("*.py"):
        src = py.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(import|from) (urllib|http\.client|socket|requests)\b", src, re.M), py.name


# ---------------------------------------------------------------- the tools, through bot.py


def ken(*args, cwd, timeout=300):
    return subprocess.run([*KEN, *map(str, args)], capture_output=True, text=True, cwd=cwd, timeout=timeout)


def brief(r):
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


@pytest.fixture(scope="module")
def footage(tmp_path_factory):
    """12 s, 1280x720, a tone with silence from 4 to 7 s; and a 'speech' clip with an 'um' at 2.0-2.6 s."""
    if not HAVE_FFMPEG:
        pytest.skip("needs ffmpeg and ffprobe")
    d = tmp_path_factory.mktemp("footage")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=12",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=12", "-af", "volume=enable='between(t,4,7)':volume=0",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / "talk.mp4")], check=True)
    words = [{"w": w, "s": s, "e": e} for w, s, e in [("So", 0.2, 0.5), ("here's", 0.6, 1.0), ("the", 1.0, 1.2),
             ("trick,", 1.2, 1.8), ("um", 2.0, 2.6), ("pricing", 2.8, 3.4), ("matters.", 3.4, 3.9),
             ("Then", 7.2, 7.6), ("we", 7.6, 7.8), ("ship", 7.8, 8.3), ("it.", 8.3, 8.8)]]
    (d / "talk.words.json").write_text(json.dumps(words))
    return d


@needs_ffmpeg
def test_doctor_runs_and_an_unknown_or_sneaky_tool_is_refused(footage):
    r = ken("doctor", cwd=footage)
    assert r.returncode == 0 and "0 required missing" in r.stdout
    for bad in ["nope", "../../bot", "_common/runner", "Cut"]:
        r = ken(bad, cwd=footage)
        assert r.returncode == 2 and "no video tool called" in r.stderr, bad
    assert "silence" in ken("nope", cwd=footage).stderr


@needs_ffmpeg
def test_kenwords_turns_transcribe_media_timings_into_the_tools_shape(footage, tmp_path):
    r = ken("kenwords", footage / "talk.words.json", "-o", tmp_path / "words.json", cwd=footage)
    assert r.returncode == 0 and "11 words" in r.stdout
    out = json.loads((tmp_path / "words.json").read_text())
    assert out["words"][4] == {"word": "um", "start": 2.0, "end": 2.6}
    (tmp_path / "empty.json").write_text("[]")
    assert ken("kenwords", tmp_path / "empty.json", "-o", tmp_path / "x.json", cwd=footage).returncode == 1


@needs_ffmpeg
def test_cut_pauses_removes_the_gap_and_leaves_the_original(footage, tmp_path):
    src = tmp_path / "talk.mp4"
    shutil.copy(footage / "talk.mp4", src)
    before = src.stat().st_size
    d = brief(ken("silence", src, "--json-brief", cwd=tmp_path))
    assert d["status"] == "completed" and d["verified"] is True
    assert 8.5 < d["summary"]["duration_s"] < 10.0  # 12 s minus most of the 3 s gap
    assert src.stat().st_size == before and (tmp_path / d["output"]).exists()


@needs_ffmpeg
def test_cut_the_ums_from_word_timings(footage, tmp_path):
    shutil.copy(footage / "talk.mp4", tmp_path / "talk.mp4")
    ken("kenwords", footage / "talk.words.json", "-o", tmp_path / "words.json", cwd=tmp_path)
    r = ken("silence", "talk.mp4", "--filler", "--words", "words.json", "--list", "--json", cwd=tmp_path)
    assert r.returncode == 0, r.stderr[-2000:]
    d = json.loads(r.stdout)
    removed = json.dumps(d)
    assert '"um"' in removed or "'um'" in removed  # the filler it found, by its word


@needs_ffmpeg
def test_find_a_said_word_and_cut_there(footage, tmp_path):
    shutil.copy(footage / "talk.mp4", tmp_path / "talk.mp4")
    ken("kenwords", footage / "talk.words.json", "-o", tmp_path / "words.json", cwd=tmp_path)
    found = brief(ken("scenes", "talk.mp4", "--find", "pricing", "--words", "words.json", "--json-brief", cwd=tmp_path))
    match = found["find"]["matches"][0]
    assert match["start"] == pytest.approx(2.8) and match["end"] == pytest.approx(3.4)
    d = brief(ken("cut", "talk.mp4", "--start", match["start"], "--end", 8.8, "--accurate", "--json-brief", cwd=tmp_path))
    assert d["status"] == "completed" and d["summary"]["duration_s"] == pytest.approx(6.0, abs=0.1)


@needs_ffmpeg
def test_loudness_lands_on_the_reels_target(footage, tmp_path):
    shutil.copy(footage / "talk.mp4", tmp_path / "talk.mp4")
    r = ken("loudness", "talk.mp4", "--target", "-14", "-o", "loud.mp4", "--json", cwd=tmp_path)
    assert r.returncode == 0, r.stderr[-2000:]
    d = json.loads(r.stdout)
    step = next(v for v in d["verification"] if v["step"] == "loudness")
    assert d["verified"] is True and step["ok"] and abs(step["measured"]["lufs"] + 14) <= 1.0
    # measured again by the check tool, not taken on the writer's word
    again = json.loads(ken("check", "loud.mp4", "--platform", "youtube", "--json-brief", cwd=tmp_path).stdout)
    assert {c["check"]: c["status"] for c in again["checks"]}["loudness"] == "PASS"


@needs_ffmpeg
def test_reels_check_fails_a_wide_file_and_passes_once_fixed(footage, tmp_path):
    shutil.copy(footage / "talk.mp4", tmp_path / "talk.mp4")
    r = ken("check", "talk.mp4", "--platform", "reels", "--json-brief", cwd=tmp_path)
    assert r.returncode != 0
    failed = {c["check"] for c in json.loads(r.stdout)["checks"] if c["status"] == "FAIL"}
    assert "aspect" in failed
    brief(ken("export", "talk.mp4", "--preset", "reels", "--fit", "crop", "-o", "reel.mp4", "--json-brief", cwd=tmp_path))
    d = json.loads(ken("check", "reel.mp4", "--platform", "reels", "--json-brief", cwd=tmp_path).stdout)
    statuses = {c["check"]: c["status"] for c in d["checks"]}
    assert statuses["aspect"] == "PASS" and statuses["loudness"] == "PASS", statuses


@needs_ffmpeg
def test_blur_a_box_and_look_at_it(footage, tmp_path):
    shutil.copy(footage / "talk.mp4", tmp_path / "talk.mp4")
    d = brief(ken("redact", "talk.mp4", "--rect", "100:100:240:120", "--mode", "pixelate", "--json-brief", cwd=tmp_path))
    assert d["status"] == "completed"
    out = d["output"]
    look = brief(ken("look", out, "--tiles", "3x2", "--json-brief", cwd=tmp_path))
    assert look["status"] == "completed" and (tmp_path / look["output"]).stat().st_size > 1000


@needs_ffmpeg
def test_in_the_app_its_own_program_runs_a_tool_by_path(footage, tmp_path):
    """verify.py starts each tool as `sys.executable <tool>.py`; in the app sys.executable is Ken's engine, so bot.py
    runs a script from the skill's folder when frozen, and nothing else."""
    shutil.copy(footage / "talk.mp4", tmp_path / "talk.mp4")
    frozen = ("import runpy, sys; sys.frozen = True; sys.argv = sys.argv[1:]; "
              f"runpy.run_path({str(ROOT / 'bot.py')!r}, run_name='__main__')")
    r = subprocess.run([sys.executable, "-c", frozen, "bot.py", str(SCRIPTS / "probe.py"), "talk.mp4", "--json-brief"],
                       capture_output=True, text=True, cwd=tmp_path, timeout=120)
    assert r.returncode == 0 and json.loads(r.stdout)["duration"] == pytest.approx(12.0, abs=0.1), r.stderr[-1500:]
    evil = tmp_path / "video-tools-evil.py"
    evil.write_text("print('ran')")
    r = subprocess.run([sys.executable, "-c", frozen, "bot.py", str(evil)], capture_output=True, text=True, cwd=tmp_path, timeout=60)
    assert r.returncode == 2 and "ran" not in r.stdout
