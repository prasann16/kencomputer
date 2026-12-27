"""Projects: one piece of their ongoing work each, a folder in Ken's workspace with a one-page README. SOUL.md lists
them under '## Projects'; Brain shows each page to read and edit; a background job can be tagged with one. Nothing
outside the workspace is ever read or written, and a Ken with no projects behaves as before."""

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("KEN_HOME", __import__("tempfile").mkdtemp())  # never a live Ken (see conftest.py)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import engine as engine_mod  # noqa: E402
from engine import HOME, Engine, project_lines  # noqa: E402
from test_engine import FakeBrain, settle  # noqa: E402
from web import WebApp  # noqa: E402

SOUL = """# You are Ken

## About my human
- Likes: short answers

## Projects (each folder has a README)
- Garden shed: shed
- **Tax return**, due in April: `work/taxes/` and a spreadsheet
* Newsletter: clients/newsletter.
- A line with no folder
- Passwords: ../secrets
- System: /etc
- Home: .

## Style
- Plain: words
"""


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path, FakeBrain())
    e.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    e.home_cwd.mkdir()
    e.agents_dir.mkdir()
    return e


def soul(engine, text=SOUL):
    (engine.home_cwd / "SOUL.md").write_text(text)


async def signed_in(engine, aiohttp_client):
    app = WebApp(engine, engine.home)
    client = await aiohttp_client(app.build())
    await client.get(f"/login?token={app.token}", allow_redirects=False)
    return client


# ------------------------------------------------------------------ the list in SOUL.md

def test_only_the_projects_section_is_read():
    assert project_lines(SOUL) == [("Garden shed", "shed"), ("Tax return, due in April", "work/taxes/"),
                                   ("Newsletter", "clients/newsletter"), ("Passwords", "../secrets"),
                                   ("System", "/etc")]
    assert project_lines("") == [] and project_lines("# You are Ken\n- Likes: tea\n") == []
    assert project_lines("### projects\n- A: a\n# Other\n- B: b\n") == [("A", "a")]
    assert project_lines("## Projects I dropped\n- A: a\n") == [("A", "a")]  # the heading may say more
    assert project_lines("## Projectsx\n- A: a\n") == []


def test_no_projects_changes_nothing(engine):
    assert engine.list_projects() == []  # no SOUL.md at all
    soul(engine, "# You are Ken\n")
    assert engine.about(HOME)["projects"] == []
    engine.create_agent("Brand", context="Grow my following.")
    assert "projects" not in engine.about("brand")  # an agent has its own folder, not projects


def test_listed_projects_with_their_first_line(engine):
    soul(engine)
    (engine.home_cwd / "shed").mkdir()
    (engine.home_cwd / "shed" / "README.md").write_text("# Garden shed\n\nA **small** shed behind the house.\n")
    (engine.home_cwd / "taxes").mkdir()  # written from Ken's home ("work/taxes/"); no page yet
    got = engine.list_projects()
    assert [(p["id"], p["name"], p["about"]) for p in got] == [
        ("shed", "Garden shed", "A small shed behind the house."),
        ("taxes", "Tax return, due in April", ""),
        ("clients/newsletter", "Newsletter", ""),  # listed before its folder exists
    ]
    assert got[0]["path"] == str((engine.home_cwd / "shed").resolve())
    assert engine.about(HOME)["projects"] == got


def test_a_project_listed_twice_shows_once(engine):
    soul(engine, "## Projects\n- Shed: shed\n- Shed again: ./shed/\n- Also: work/shed\n")
    assert [p["name"] for p in engine.list_projects()] == ["Shed"]


# ------------------------------------------------------------------ nothing outside the workspace

def test_nothing_outside_the_workspace_is_listed_or_opened(engine, tmp_path):
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "README.md").write_text("the keys")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "README.md").write_text("not Ken's")
    (engine.home_cwd / "link").symlink_to(outside, target_is_directory=True)  # a folder that leads out
    (engine.home_cwd / "real").mkdir()
    (engine.home_cwd / "real" / "README.md").symlink_to(tmp_path / "secrets" / "README.md")  # a page that leads out
    soul(engine, "## Projects\n- Up: ../secrets\n- Abs: /etc\n- Tilde: ~\n- Self: .\n- Link: link\n- Page: real\n"
                 f"- Full: {tmp_path / 'secrets'}\n- Deep: shed/../../secrets\n- Soul: SOUL.md\n")
    assert engine.list_projects() == []
    for key in ("../secrets", "..", "/etc", "link", "real", "shed/../../secrets", ".", "", "SOUL.md", str(tmp_path / "secrets")):
        with pytest.raises(KeyError):
            engine.read_project(key)
        with pytest.raises(KeyError):
            engine.write_project(key, "x")
    assert (tmp_path / "secrets" / "README.md").read_text() == "the keys" and (outside / "README.md").read_text() == "not Ken's"
    # A name that is also a folder of Ken's own (its memory, beside the workspace) means a folder in the workspace.
    (engine.home / "memory").mkdir()
    soul(engine, "## Projects\n- Memory: memory\n")
    assert engine.list_projects()[0]["path"] == str(engine.home_cwd.resolve() / "memory")


def test_a_real_folder_is_not_reachable_unless_listed(engine):
    (engine.home_cwd / "shed").mkdir()
    (engine.home_cwd / "shed" / "README.md").write_text("Shed")
    (engine.home_cwd / "private").mkdir()
    (engine.home_cwd / "private" / "README.md").write_text("Not a project")
    soul(engine, "## Projects\n- Shed: shed\n")
    assert engine.read_project("shed")["text"] == "Shed"
    for key in ("private", "shed/../private", "shed/README.md"):
        with pytest.raises(KeyError):
            engine.read_project(key)


# ------------------------------------------------------------------ reading and editing a page

def test_read_and_write_a_page(engine):
    soul(engine)
    page = engine.read_project("clients/newsletter")
    assert page["text"] == "" and page["cut"] is False and page["name"] == "Newsletter"
    engine.write_project("clients/newsletter", "# Newsletter\n\nGoes out on Fridays.\n\n\n")
    assert (engine.home_cwd / "clients" / "newsletter" / "README.md").read_text() == "# Newsletter\n\nGoes out on Fridays.\n"
    assert engine.read_project("clients/newsletter")["text"].startswith("# Newsletter")
    assert engine.list_projects()[-1]["about"] == "Goes out on Fridays."


def test_a_page_of_any_size_does_not_blow_up_the_screen(engine, monkeypatch):
    monkeypatch.setattr(engine_mod, "PROJECT_PAGE_SHOWN", 1000)
    monkeypatch.setattr(engine_mod, "PROJECT_PAGE_MAX", 5000)
    soul(engine, "## Projects\n- Shed: shed\n")
    (engine.home_cwd / "shed").mkdir()
    (engine.home_cwd / "shed" / "README.md").write_text("x" * 50_000)
    page = engine.read_project("shed")
    assert len(page["text"]) == 1000 and page["cut"] is True
    assert len(engine.list_projects()[0]["about"]) <= 140
    with pytest.raises(ValueError):
        engine.write_project("shed", "y" * 5001)
    assert (engine.home_cwd / "shed" / "README.md").stat().st_size == 50_000
    (engine.home_cwd / "shed" / "README.md").write_bytes(b"\xff\xfe not text \x00")  # not readable text: still no error
    assert engine.read_project("shed")["cut"] is False and engine.list_projects()[0]["id"] == "shed"


# ------------------------------------------------------------------ the API Brain uses

async def test_the_api(engine, aiohttp_client):
    soul(engine)
    (engine.home_cwd / "shed").mkdir()
    (engine.home_cwd / "shed" / "README.md").write_text("# Garden shed\nA small shed.\n")
    client = await signed_in(engine, aiohttp_client)
    about = await (await client.get("/api/about/home")).json()
    assert [p["id"] for p in about["projects"]] == ["shed", "taxes", "clients/newsletter"]
    page = await (await client.get("/api/about/home/projects/shed")).json()
    assert page["text"] == "# Garden shed\nA small shed.\n" and page["cut"] is False and page["name"] == "Garden shed"
    # A folder below the top one, the way the page sends it (encoded) and plain.
    for path in ("/api/about/home/projects/clients%2Fnewsletter", "/api/about/home/projects/clients/newsletter"):
        assert (await client.get(path)).status == 200
    r = await client.put("/api/about/home/projects/shed", json={"text": "# Garden shed\nRoof is on."})
    assert r.status == 200 and (await r.json())["projects"][0]["about"] == "Roof is on."
    assert (engine.home_cwd / "shed" / "README.md").read_text() == "# Garden shed\nRoof is on.\n"
    assert (await client.put("/api/about/home/projects/shed", json={"text": "z" * (engine_mod.PROJECT_PAGE_MAX + 1)})).status == 400


async def test_the_api_keeps_to_the_workspace(engine, aiohttp_client, tmp_path):
    soul(engine, "## Projects\n- Shed: shed\n- Up: ../secrets\n")
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "README.md").write_text("the keys")
    (engine.home / "memory").mkdir()
    (engine.home / "memory" / "README.md").write_text("a note")
    client = await signed_in(engine, aiohttp_client)
    for key in ("..%2Fsecrets", "../secrets", "%2E%2E%2Fsecrets", "shed%2F..%2F..%2Fsecrets", "shed/../../secrets",
                "..%2Fmemory", "%2Fetc", "nothing", "shed%2FREADME.md"):
        assert (await client.get(f"/api/about/home/projects/{key}")).status == 404, key
        assert (await client.put(f"/api/about/home/projects/{key}", json={"text": "x"})).status in (404, 405), key
    assert (tmp_path / "secrets" / "README.md").read_text() == "the keys"
    engine.create_agent("Brand", context="Grow my following.")
    assert (await client.get("/api/about/brand/projects/shed")).status == 404  # projects are Ken's, not an agent's


async def test_the_api_needs_the_sign_in(engine, aiohttp_client):
    soul(engine, "## Projects\n- Shed: shed\n")
    client = await aiohttp_client(WebApp(engine, engine.home).build())
    assert (await client.get("/api/about/home/projects/shed")).status in (401, 403)


# ------------------------------------------------------------------ what Ken is told

def test_ken_is_told_how_projects_work():
    import bot

    text = bot.SYSTEM_PROMPT
    assert "PROJECTS:" in text and "'## Projects'" in text and "'- Name: folder'" in text
    assert str(bot.WORKSPACE) in text and "README.md" in text
    for said in ("more than a day", "Read it before you work on that project", "update it after", "keep it to one page",
                 "if the work is for them, it is a project", "suggest an agent instead", "your memory folder"):
        assert said in text, said
    assert "PROJECTS:" in bot.build_system()
    # The example line Ken is given is one the list understands.
    assert project_lines("## Projects\n- Name: folder\n") == [("Name", "folder")]


def test_ken_is_told_a_job_can_carry_its_project(engine):
    assert '"for_project"' in engine.kit(HOME)
    engine.create_agent("Brand", context="Grow my following.")
    assert '"for_project"' not in engine.kit("brand")


# ------------------------------------------------------------------ a background job for a project

def job_system(engine):
    return [a["system"] for a in engine.brain.asks if "You are a background job" in a["system"]]


async def test_a_job_tagged_with_a_project_is_told_to_read_its_page(engine):
    soul(engine)
    (engine.home_cwd / "shed").mkdir()
    for asked in ("shed", "Garden Shed", "newsletter"):
        engine.handle_request({"type": "run", "title": "Paint", "prompt": "paint it", "for_project": asked})
        await settle(engine)
    told = job_system(engine)
    assert len(told) == 3 and all(engine.list_runs(project=HOME)[i]["status"] == "done" for i in range(3))
    shed = str((engine.home_cwd / "shed").resolve())
    assert sum(f'part of their project "Garden shed", in {shed}: read its README.md before anything else' in t for t in told) == 2
    assert sum('part of their project "Newsletter"' in t for t in told) == 1
    assert all(a["cwd"] == str(engine.home_cwd) for a in engine.brain.asks)  # Ken's own folder, as for any job
    assert not engine.run_projects


async def test_a_job_with_no_project_or_an_unknown_one_runs_as_before(engine):
    soul(engine)
    for extra in ({}, {"for_project": "../secrets"}, {"for_project": {"not": "a name"}}, {"for_project": ""}):
        engine.handle_request({"type": "run", "title": "Plain", "prompt": "do it", **extra})
        await settle(engine)
    told = job_system(engine)
    assert len(told) == 4 and not any("part of their project" in t for t in told)
    assert all(r["status"] == "done" for r in engine.list_runs(project=HOME)) and not engine.run_projects
