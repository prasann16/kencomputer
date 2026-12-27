"""Projects: one piece of their ongoing work each, a folder in Ken's workspace with a one-page README. SOUL.md lists
them under '## Projects'; Brain shows each page to read and edit, with the folder's files below it to open (read-only);
a background job can be tagged with one. Nothing outside the workspace is ever read or written, nothing outside a
project's own folder is listed or served, and a Ken with no projects behaves as before."""

import os
import shutil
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


# ------------------------------------------------------------------ the folder's files, below the page

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8cfc0f01f00050001ff"
                    "a65c9b5d0000000049454e44ae426082")  # one pixel


def shed(engine, files=()):
    """A project folder with a page and these files, each a second older than the one before."""
    root = engine.home_cwd / "shed"
    root.mkdir(exist_ok=True)
    (root / "README.md").write_text("# Garden shed\n")
    for i, (rel, data) in enumerate(files):
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data if isinstance(data, bytes) else data.encode())
        os.utime(f, (2_000_000_000 - i, 2_000_000_000 - i))
    soul(engine, "## Projects\n- Garden shed: shed\n")
    return root


def test_the_folder_is_listed_newest_first_without_its_page(engine):
    root = shed(engine, [("plan.md", "# Plan\n"), ("photos/front.png", PNG), ("quote.pdf", b"%PDF-1.4"), ("old notes.txt", "x" * 2000)])
    os.utime(root / "photos", (1_999_999_990, 1_999_999_990))
    got = engine.list_project_files("shed")
    assert [(i["name"], i["path"], i["folder"], i["size"]) for i in got["items"]] == [
        ("plan.md", "plan.md", False, 7), ("quote.pdf", "quote.pdf", False, 8), ("old notes.txt", "old notes.txt", False, 2000),
        ("photos", "photos", True, 0)]
    assert got["items"][0]["mtime"] == 2_000_000_000 and got["total"] == 4 and got["path"] == ""
    assert got["more"] is False and got["capped"] is False and got["skipped"] == []
    inside = engine.list_project_files("shed", "photos")
    assert [(i["name"], i["path"]) for i in inside["items"]] == [("front.png", "photos/front.png")] and inside["path"] == "photos"
    assert engine.list_project_files("shed", "photos/")["total"] == 1
    # A project listed before its folder exists, and an empty folder: nothing, no error.
    soul(engine, "## Projects\n- Garden shed: shed\n- Trip: trip\n")
    assert engine.list_project_files("trip")["items"] == []
    (root / "empty").mkdir()
    assert engine.list_project_files("shed", "empty")["items"] == []
    with pytest.raises(KeyError):
        engine.list_project_files("shed", "plan.md")  # a file is not a folder
    with pytest.raises(KeyError):
        engine.list_project_files("shed", "nothing-here/deeper/../..")


def test_listing_never_opens_a_file(engine, monkeypatch):
    root = shed(engine, [(f"f{i}.bin", b"x") for i in range(20)])
    (root / "locked.bin").write_bytes(b"secret")
    (root / "locked.bin").chmod(0)  # can't be read at all: still listed, from its name, size and date
    opened = []
    real = Path.open
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: (opened.append(self.name), real(self, *a, **k))[1])
    got = engine.list_project_files("shed")
    (root / "locked.bin").chmod(0o600)
    assert got["total"] == 21 and "locked.bin" in [i["name"] for i in got["items"]]
    assert set(opened) <= {"SOUL.md", "README.md"}  # the list of projects, never a file of the folder


def test_a_big_folder_comes_a_page_at_a_time_and_is_capped(engine, monkeypatch):
    shed(engine, [(f"shot-{i:03}.txt", "x") for i in range(250)])
    first = engine.list_project_files("shed")
    assert len(first["items"]) == 100 and first["total"] == 250 and first["more"] is True
    assert first["items"][0]["name"] == "shot-000.txt"  # the newest
    second = engine.list_project_files("shed", offset=100)
    third = engine.list_project_files("shed", offset=200)
    assert len(second["items"]) == 100 and second["more"] is True and len(third["items"]) == 50 and third["more"] is False
    names = [i["name"] for page in (first, second, third) for i in page["items"]]
    assert names == [f"shot-{i:03}.txt" for i in range(250)]  # every file once, in order
    assert engine.list_project_files("shed", offset=5000)["items"] == []
    assert len(engine.list_project_files("shed", offset=-5, limit=10_000)["items"]) == 100  # never more than a page
    monkeypatch.setattr(engine_mod, "PROJECT_FILES_SCAN", 120)  # a folder of thousands: only so many are looked at
    capped = engine.list_project_files("shed")
    assert capped["capped"] is True and capped["total"] <= 120 and len(capped["items"]) == 100


def test_machinery_and_hidden_things_are_not_listed_or_opened(engine):
    root = shed(engine, [("notes.md", "hi"), (".env", "KEY=1"), (".git/config", "x"), ("node_modules/pkg/index.js", "x"),
                         ("__pycache__/a.pyc", "x"), (".venv/bin/python", "x"), ("myenv/pyvenv.cfg", "x"), ("myenv/lib/a.py", "x"),
                         ("dist/app.js", "x"), ("build/out.bin", "x"), ("site/Node_Modules/x.js", "x"), ("site/index.html", "x"),
                         ("docs/.secret/key.txt", "x"), ("build.md", "a file, not a folder")])
    got = engine.list_project_files("shed")
    assert sorted(i["name"] for i in got["items"]) == ["build.md", "docs", "notes.md", "site"]
    assert got["skipped"] == ["__pycache__", "build", "dist", "myenv", "node_modules"]  # named, so the screen can say so
    assert [i["name"] for i in engine.list_project_files("shed", "site")["items"]] == ["index.html"]
    assert engine.list_project_files("shed", "docs")["items"] == []
    for rel in (".env", ".git", ".git/config", "node_modules", "node_modules/pkg/index.js", "__pycache__/a.pyc", ".venv/bin/python",
                "myenv", "myenv/lib/a.py", "dist/app.js", "build/out.bin", "site/Node_Modules/x.js", "docs/.secret/key.txt"):
        with pytest.raises(KeyError):
            engine.project_file("shed", rel)
        with pytest.raises(KeyError):
            engine.list_project_files("shed", rel)
    assert engine.project_file("shed", "build.md") == root.resolve() / "build.md"


def test_files_stay_inside_their_own_project(engine, tmp_path):
    root = shed(engine, [("plan.md", "the plan"), ("photos/front.png", PNG)])
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "keys.txt").write_text("the keys")
    (engine.home_cwd / "diary").mkdir()
    (engine.home_cwd / "diary" / "today.md").write_text("in the workspace, but not this project")
    (engine.home_cwd / "shed-two").mkdir()
    (engine.home_cwd / "shed-two" / "x.md").write_text("a neighbour whose name starts the same")
    (root / "out-file.txt").symlink_to(tmp_path / "secrets" / "keys.txt")  # links that lead out of the project
    (root / "out-dir").symlink_to(tmp_path / "secrets", target_is_directory=True)
    (root / "sideways").symlink_to(engine.home_cwd / "diary", target_is_directory=True)  # still the workspace: still out
    (root / "soul.md").symlink_to(engine.home_cwd / "SOUL.md")
    (root / "loop").symlink_to(root / "loop2")
    (root / "loop2").symlink_to(root / "loop")
    (root / "inside.md").symlink_to(root / "plan.md")  # a link that stays in the project is fine
    (root / "to-hidden").symlink_to(root / ".env")
    (root / ".env").write_text("KEY=1")
    assert sorted(i["name"] for i in engine.list_project_files("shed")["items"]) == ["inside.md", "photos", "plan.md"]
    assert engine.read_project_file("shed", "inside.md")["text"] == "the plan"
    assert engine.project_file("shed", "photos/front.png").read_bytes() == PNG
    full = str(tmp_path / "secrets" / "keys.txt")
    for rel in ("../secrets/keys.txt", "..", ".", "", "/etc/passwd", full, "~", "~/.ssh/id_rsa", "photos/../../diary/today.md",
                "photos/..", "photos/../plan.md", "./plan.md", "photos//front.png", "/plan.md", "photos\\front.png",
                "..\\secrets\\keys.txt", "plan.md\x00.png", "%2e%2e/secrets/keys.txt", "..%2Fsecrets%2Fkeys.txt",
                "out-file.txt", "out-dir/keys.txt", "sideways/today.md", "soul.md", "loop", "to-hidden", "README.md/..",
                "../shed-two/x.md", "../shed/plan.md", "photos", "nothing.txt", None, 7):
        with pytest.raises(KeyError):
            engine.project_file("shed", rel)
        with pytest.raises((KeyError, ValueError)):
            engine.read_project_file("shed", rel)
    for sub in ("..", "../diary", "/", "/etc", "~", "out-dir", "sideways", "photos/..", "photos/../..", "loop", ".git"):
        with pytest.raises(KeyError):
            engine.list_project_files("shed", sub)
    for key in ("diary", "shed-two", "../secrets", "shed/photos", "", "."):  # only a listed project has files
        with pytest.raises(KeyError):
            engine.list_project_files(key)
        with pytest.raises(KeyError):
            engine.project_file(key, "today.md")
    assert (tmp_path / "secrets" / "keys.txt").read_text() == "the keys"


def test_a_text_file_is_read_in_place_and_a_long_one_is_cut(engine, monkeypatch):
    monkeypatch.setattr(engine_mod, "PROJECT_PAGE_SHOWN", 1000)
    shed(engine, [("research/long.md", "y" * 5000), ("data.csv", "a,b\n1,2\n"), ("quote.pdf", b"%PDF-1.4"), ("raw.bin", b"\xff\x00")])
    long = engine.read_project_file("shed", "research/long.md")
    assert len(long["text"]) == 1000 and long["cut"] is True and long["name"] == "long.md"
    assert engine.read_project_file("shed", "data.csv") == {"name": "data.csv", "path": "data.csv", "text": "a,b\n1,2\n", "cut": False}
    for rel in ("quote.pdf", "raw.bin"):  # not text: looked at or downloaded, never read into the page
        with pytest.raises(ValueError):
            engine.read_project_file("shed", rel)


async def test_the_files_api(engine, aiohttp_client):
    shed(engine, [("plan.md", "# Plan\n"), ("photos/front.png", PNG), ("quote.pdf", b"%PDF-1.4"), ("page.html", "<script>1</script>"),
                  ("logo.svg", "<svg xmlns='http://www.w3.org/2000/svg'/>"), ("clients/a b/né.txt", "hello")])
    client = await signed_in(engine, aiohttp_client)
    got = await (await client.get("/api/about/home/project-files/shed")).json()
    assert [i["name"] for i in got["items"]][:4] == ["plan.md", "quote.pdf", "page.html", "logo.svg"]
    assert {i["name"] for i in got["items"][4:]} == {"photos", "clients"} and got["total"] == 6
    inside = await (await client.get("/api/about/home/project-files/shed", params={"path": "clients/a b"})).json()
    assert inside["items"][0]["path"] == "clients/a b/né.txt"
    assert (await (await client.get("/api/about/home/project-files/shed?offset=3")).json())["items"][0]["name"] == "logo.svg"
    assert (await client.get("/api/about/home/project-files/shed?offset=abc")).status == 400
    file = "/api/about/home/project-file/shed"
    text = await (await client.get(file, params={"path": "clients/a b/né.txt", "text": "1"})).json()
    assert text["text"] == "hello" and text["cut"] is False
    assert (await client.get(file, params={"path": "quote.pdf", "text": "1"})).status == 400
    # The file itself: a picture or a PDF opens, anything that could run as a page under Ken's sign-in downloads.
    r = await client.get(file, params={"path": "photos/front.png"})
    assert r.status == 200 and await r.read() == PNG and r.headers["Content-Disposition"].startswith("inline")
    assert r.headers["X-Content-Type-Options"] == "nosniff" and "sandbox" in r.headers["Content-Security-Policy"]
    assert (await client.get(file, params={"path": "quote.pdf"})).headers["Content-Disposition"].startswith("inline")
    for rel in ("page.html", "logo.svg", "plan.md"):
        assert (await client.get(file, params={"path": rel})).headers["Content-Disposition"].startswith("attachment"), rel
    assert (await client.get(file, params={"path": "photos/front.png", "download": "1"})).headers["Content-Disposition"].startswith("attachment")
    # Read-only: nothing writes or removes a file through these.
    for method in (client.put, client.post, client.delete):
        assert (await method(file, params={"path": "plan.md"}, json={"text": "x"})).status == 405
        assert (await method("/api/about/home/project-files/shed", json={})).status == 405
    assert (engine.home_cwd / "shed" / "plan.md").read_text() == "# Plan\n"


async def test_a_picture_gets_a_small_copy_for_the_list(engine, aiohttp_client, monkeypatch):
    root = shed(engine, [("tiny.png", PNG), ("plan.md", "# Plan\n")])
    app = WebApp(engine, engine.home)
    client = await aiohttp_client(app.build())
    await client.get(f"/login?token={app.token}", allow_redirects=False)
    file = "/api/about/home/project-file/shed"
    r = await client.get(file, params={"path": "tiny.png", "thumb": "1"})  # a small picture is its own thumbnail
    assert r.status == 200 and await r.read() == PNG and r.headers["X-Content-Type-Options"] == "nosniff"
    assert (await client.get(file, params={"path": "plan.md", "thumb": "1"})).status == 404  # not a picture
    assert (await client.get(file, params={"path": "../tiny.png", "thumb": "1"})).status == 404
    if not shutil.which("ffmpeg"):
        return
    import subprocess
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=1600x1200", "-frames:v", "1", str(root / "big.png")], check=True)
    monkeypatch.setattr(WebApp, "THUMB_AS_IS", 1000)
    r = await client.get(file, params={"path": "big.png", "thumb": "1"})
    small = await r.read()
    assert r.status == 200 and r.content_type == "image/jpeg" and small[:2] == b"\xff\xd8" and len(small) < (root / "big.png").stat().st_size
    kept = list(app.previews.glob("*.thumb.jpg"))
    assert len(kept) == 1 and not list(app.previews.glob("*.part.jpg"))
    made = kept[0].stat().st_mtime_ns
    assert (await client.get(file, params={"path": "big.png", "thumb": "1"})).status == 200 and kept[0].stat().st_mtime_ns == made  # made once
    (root / "broken.png").write_bytes(b"not a picture at all" * 200)  # can't be drawn: no thumbnail, and nothing left behind
    assert (await client.get(file, params={"path": "broken.png", "thumb": "1"})).status == 404
    assert len(list(app.previews.glob("*.jpg"))) == 1
    monkeypatch.setattr(WebApp, "THUMB_SOURCE_MAX", 2000)  # too big to shrink: the row shows a plain icon
    (root / "huge.png").write_bytes((root / "big.png").read_bytes() * 30)
    assert (await client.get(file, params={"path": "huge.png", "thumb": "1"})).status == 404
    monkeypatch.setattr(WebApp, "PICTURE_INLINE_MAX", 2000)  # and too big to draw on the page: a download
    assert (await client.get(file, params={"path": "big.png"})).headers["Content-Disposition"].startswith("attachment")


async def test_the_files_api_keeps_to_the_project(engine, aiohttp_client, tmp_path):
    root = shed(engine, [("plan.md", "the plan"), (".env", "KEY=1"), ("node_modules/a.js", "x")])
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "keys.txt").write_text("the keys")
    (engine.home_cwd / "diary").mkdir()
    (engine.home_cwd / "diary" / "today.md").write_text("private")
    (root / "out.txt").symlink_to(tmp_path / "secrets" / "keys.txt")
    (root / "out-dir").symlink_to(tmp_path / "secrets", target_is_directory=True)
    client = await signed_in(engine, aiohttp_client)
    file, listing = "/api/about/home/project-file/shed", "/api/about/home/project-files/shed"
    full = str(tmp_path / "secrets" / "keys.txt")
    for rel in ("../secrets/keys.txt", "..%2Fsecrets%2Fkeys.txt", "%2E%2E%2Fsecrets%2Fkeys.txt", "%252E%252E%252Fsecrets%252Fkeys.txt",
                "..", "/etc/passwd", "%2Fetc%2Fpasswd", full, "~/.ssh/id_rsa", "%7E", "../diary/today.md", "x/../../diary/today.md",
                "..%5Csecrets%5Ckeys.txt", "plan.md%00", "out.txt", "out-dir/keys.txt", ".env", "node_modules/a.js", "", "nothing.txt"):
        for how in ("", "&text=1", "&thumb=1", "&download=1"):
            r = await client.get(f"{file}?path={rel}{how}")  # as written, so the server does the decoding
            assert r.status == 404, (rel, how)
            assert b"the keys" not in await r.read()
    for sub in ("..", "..%2F..", "%2E%2E", "/", "%2Fetc", "~", "out-dir", "../diary", ".git", "node_modules", "plan.md"):
        assert (await client.get(f"{listing}?path={sub}")).status == 404, sub
    # The project's name is held to the list in SOUL.md too.
    for key in ("diary", "..%2Fsecrets", "../secrets", "%2E%2E%2Fsecrets", "shed%2F..%2Fdiary", "shed/../diary", "%2Fetc", "nothing"):
        assert (await client.get(f"/api/about/home/project-files/{key}")).status == 404, key
        assert (await client.get(f"/api/about/home/project-file/{key}?path=today.md")).status == 404, key
        assert (await client.get(f"/api/about/home/project-file/{key}?path=keys.txt")).status == 404, key
    engine.create_agent("Brand", context="Grow my following.")
    assert (await client.get("/api/about/brand/project-files/shed")).status == 404  # projects are Ken's, not an agent's
    assert (await client.get("/api/about/brand/project-file/shed?path=plan.md")).status == 404


async def test_the_files_api_needs_the_sign_in(engine, aiohttp_client):
    shed(engine, [("plan.md", "the plan"), ("a.png", PNG)])
    client = await aiohttp_client(WebApp(engine, engine.home).build())
    for path in ("/api/about/home/project-files/shed", "/api/about/home/project-file/shed?path=plan.md",
                 "/api/about/home/project-file/shed?path=plan.md&text=1", "/api/about/home/project-file/shed?path=a.png&thumb=1"):
        r = await client.get(path)
        assert r.status in (401, 403) and b"the plan" not in await r.read(), path


# ------------------------------------------------------------------ what Ken is told

def test_ken_is_told_how_projects_work():
    import bot

    text = bot.SYSTEM_PROMPT
    assert "PROJECTS:" in text and "'## Projects'" in text and "'- Name: folder'" in text
    assert str(bot.WORKSPACE) in text and "README.md" in text
    for said in ("more than a day", "A project is that folder", "The README is its front page", "images, PDFs, drafts, research, exports",
                 "is saved inside the folder", "a job tagged for_project saves there too",
                 "Read the README before you work on that project", "update it after", "keep it to one page",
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
