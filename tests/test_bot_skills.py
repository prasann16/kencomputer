"""The skills each ready-made bot leans on (kencomputer.dev/bots): every skill Ken ships names itself and says when to
use it, so any chat (a bot's, or Ken's own) finds it for that kind of job."""
import re
from pathlib import Path

SKILLS = Path(__file__).resolve().parent.parent / "skills"
BOTS = ["travel", "inbox", "day-planner", "sales-followups", "job-hunt", "money", "meals", "research", "video", "posting"]


def test_each_bot_has_its_skill_and_each_skill_says_when_to_use_it():
    for name in BOTS:
        text = (SKILLS / name / "SKILL.md").read_text()
        front = re.match(r"---\nname: (.+)\ndescription: (.+)\n---\n", text)
        assert front and front.group(1) == name, name
        assert "Use when" in front.group(2) or "Use whenever" in front.group(2), name


def test_none_of_them_sends_pays_or_applies_on_its_own():
    for name, never in [("inbox", "Never send without"), ("travel", "You never book or pay"), ("job-hunt", "never apply for them"),
                        ("money", "You never pay, cancel"), ("sales-followups", "Nothing sends"), ("posting", "Post only after")]:
        assert never in (SKILLS / name / "SKILL.md").read_text(), name


def test_clips_finds_moments_waits_for_picks_and_renders_one_at_a_time():
    text = (SKILLS / "clips" / "SKILL.md").read_text()
    front = re.match(r"---\nname: (.+)\ndescription: (.+)\n---\n", text)
    assert front and front.group(1) == "clips" and "Use when" in front.group(2)
    assert "Then stop and wait." in text and "never in parallel" in text
    named = set(re.findall(r"`([a-z-]+\.md)`", text)) - {"shortlist.md"}  # the video skill's files it leans on
    assert named and all((SKILLS / "video" / f).exists() for f in named)
