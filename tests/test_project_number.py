"""A project's number: the one figure that says whether the project is working, kept in its page under a Results
heading (a line "Number: what it counts", then "- 2026-03-14: 42. what Ken changed" lines). The engine reads it for
Home and the project's page; Ken is told to add a reading when it works on the project. A page without the section,
or with one written some other way, still lists as before."""

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("KEN_HOME", __import__("tempfile").mkdtemp())  # never a live Ken (see conftest.py)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine import HOME, Engine, project_number  # noqa: E402
from test_engine import FakeBrain  # noqa: E402
from web import WebApp  # noqa: E402

PAGE = """# Garden shed
A small shed for the tools.

## Results
Number: quotes a week
- 2026-03-01: 2
- 2026-03-08: 5. Put the phone number on the flyer
- 2026-03-15: 4 (rain all week)
Some words about the week that are not a reading.

## Next
- 2026-03-20: 99 is not a reading, it is under another heading
"""


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path, FakeBrain())
    e.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    e.home_cwd.mkdir()
    e.agents_dir.mkdir()
    (e.home_cwd / "SOUL.md").write_text("# You are Ken\n\n## Projects\n- Garden shed: shed\n- Tax return: taxes\n")
    (e.home_cwd / "shed").mkdir()
    (e.home_cwd / "shed" / "README.md").write_text(PAGE)
    (e.home_cwd / "taxes").mkdir()
    (e.home_cwd / "taxes" / "README.md").write_text("# Tax return\nDue in April.\n")
    return e


def test_the_readings_under_results():
    n = project_number(PAGE)
    assert n["label"] == "quotes a week" and n["lower"] is False
    assert [(r["date"], r["value"], r["shown"], r["note"]) for r in n["readings"]] == [
        ("2026-03-01", 2.0, "2", ""),
        ("2026-03-08", 5.0, "5", "Put the phone number on the flyer"),
        ("2026-03-15", 4.0, "4", "rain all week"),
    ]


def test_how_a_number_may_be_written():
    n = project_number("## Results\n**Number:** seconds over 60 m (lower is better).\n"
                       "* 2026-01-02: 7.75\n- 2026-01-01: 7.9 | first timing\n- 2026-01-03: $1,250.50, a good day\n"
                       "- 2026-01-04: 45% after the new page\n- 2026-01-05: -3\n- 2026-01-05: 6. corrected\n")
    assert n["label"] == "seconds over 60 m" and n["lower"] is True
    assert [(r["date"], r["value"], r["shown"], r["note"]) for r in n["readings"]] == [
        ("2026-01-01", 7.9, "7.9", "first timing"),  # sorted by day, however they were written
        ("2026-01-02", 7.75, "7.75", ""),
        ("2026-01-03", 1250.5, "$1,250.50", "a good day"),
        ("2026-01-04", 45.0, "45%", "after the new page"),
        ("2026-01-05", 6.0, "6", "corrected"),  # one a day: the last one written
    ]


def test_what_is_not_a_reading_is_left_out():
    assert project_number("# Shed\nNo results here.\n- 2026-03-01: 2\n") is None  # not under the heading
    assert project_number("## Results\nWe got more calls this week.\n") is None  # the heading, written some other way
    assert project_number("## Results\nNumber: calls\n") == {"label": "calls", "lower": False, "readings": []}
    n = project_number("## Results\n- March 1: 2\n- 2026-13-45: 2\n- 2026-03-01: many\n- 2026-03-02: 3\n### Detail\n- 2026-03-03: 4\n# Other\n- 2026-03-04: 5\n")
    assert [r["date"] for r in n["readings"]] == ["2026-03-02", "2026-03-03"]  # a smaller heading stays inside the section
    many = "## Results\n" + "".join(f"- 2026-{m:02d}-{d:02d}: {d}\n" for m in range(1, 7) for d in range(1, 21))
    assert len(project_number(many)["readings"]) == 60 and project_number(many)["readings"][-1]["date"] == "2026-06-20"


def test_each_project_lists_with_its_number(engine):
    shed, taxes = engine.list_projects()
    assert shed["number"]["label"] == "quotes a week" and shed["number"]["readings"][-1]["value"] == 4.0
    assert taxes["number"] is None and taxes["about"] == "Due in April."


async def test_the_api_carries_the_number_and_what_ken_did(engine, aiohttp_client):
    app = WebApp(engine, engine.home)
    client = await aiohttp_client(app.build())
    await client.get(f"/login?token={app.token}", allow_redirects=False)
    about = await (await client.get("/api/about/home")).json()
    assert about["projects"][0]["number"]["readings"][1]["note"] == "Put the phone number on the flyer"
    assert about["projects"][1]["number"] is None
    for n, (title, project) in enumerate([("Print flyers", "shed"), ("File the forms", "taxes"), ("Call the roofer", "Garden shed"), ("No project", "")]):
        engine.db.execute("INSERT INTO runs (id, project, title, prompt, source, status, created, finished, for_project) VALUES (?,?,?,?,?,?,?,?,?)",
                          (f"r{n}", HOME, title, "p", "you", "done", 100.0 + n, 200.0 + n, project))
    engine.db.commit()
    page = await (await client.get("/api/about/home/projects/shed")).json()
    assert page["number"]["label"] == "quotes a week"
    assert [(d["id"], d["title"], d["status"], d["ts"]) for d in page["did"]] == [("r2", "Call the roofer", "done", 202.0), ("r0", "Print flyers", "done", 200.0)]
    assert (await (await client.get("/api/about/home/projects/taxes")).json())["did"][0]["title"] == "File the forms"


def test_ken_is_told_to_keep_the_number():
    import bot

    text = bot.SYSTEM_PROMPT
    for said in ("ONE number", "'## Results'", "'Number: what it counts'", "(lower is better)", "never guess one", "under Projects"):
        assert said in text, said
    # The example lines Ken is given are ones the engine reads.
    n = project_number("## Results\nNumber: what it counts\n- 2026-03-14: 42. what you changed, if anything\n")
    assert n == {"label": "what it counts", "lower": False, "readings": [{"date": "2026-03-14", "value": 42.0, "shown": "42", "note": "what you changed, if anything"}]}
