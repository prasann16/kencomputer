"""Their own to-do list: one Markdown file, todo.md, beside SOUL.md in Ken's workspace. Ken edits it in the chat, the
Tasks card in Brain edits the same file, /todo shows it on the phone. A change touches the one line it is about and
leaves every other line as it was; only that one file is ever read or written; and under the to-dos the card lists what
Ken is doing from data it already keeps (jobs running, waiting, paused, scheduled today)."""

import json
import os
import sys
import time
from pathlib import Path

import pytest

os.environ.setdefault("KEN_HOME", __import__("tempfile").mkdtemp())  # never a live Ken (see conftest.py)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import todo  # noqa: E402
from engine import HOME, Engine  # noqa: E402
from test_engine import FakeBrain  # noqa: E402
from web import TODO_BODY_MAX, WebApp  # noqa: E402

LIST = """Things to do around the house. One line each.

## Open
- [ ] Water the plants (added Dec 20)
- [ ] Fix the gate (Dec 21)
  - the hinge is in the shed
* [ ] Call the plumber
Some words that are not a to-do.

## Someday
- repaint the fence

## Done
- [x] Buy seeds (added Dec 10, done Dec 12)
"""


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path, FakeBrain())
    e.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    e.home_cwd.mkdir()
    e.agents_dir.mkdir()
    return e


def write(engine, text=LIST):
    engine.todo_file().write_text(text)


def ident(text, words):
    return next(it["id"] for it in todo.parse(text) if it["text"] == words)


async def signed_in(engine, aiohttp_client, jobs=None):
    app = WebApp(engine, engine.home, jobs=jobs)
    client = await aiohttp_client(app.build())
    await client.get(f"/login?token={app.token}", allow_redirects=False)
    return client


# ------------------------------------------------------------------ reading the file

def test_parse_reads_every_checkbox_line_and_nothing_else():
    items = todo.parse(LIST)
    assert [(it["text"], it["note"], it["done"]) for it in items] == [
        ("Water the plants", "added Dec 20", False),
        ("Fix the gate", "Dec 21", False),
        ("Call the plumber", "", False),
        ("Buy seeds", "added Dec 10, done Dec 12", True),
    ]
    assert len({it["id"] for it in items}) == 4


def test_a_bracket_that_is_not_a_date_stays_in_the_words():
    (it,) = todo.parse("- [ ] Email Sam (the new one)\n")
    assert (it["text"], it["note"]) == ("Email Sam (the new one)", "")


def test_two_lines_that_say_the_same_get_their_own_ids():
    a, b = todo.parse("- [ ] Stretch\n- [ ] Stretch\n")
    assert a["id"] != b["id"]
    assert todo.remove("- [ ] Stretch\n- [ ] Stretch\n", b["id"]) == "- [ ] Stretch\n"


def test_an_empty_or_missing_list_is_empty():
    assert todo.parse("") == [] and todo.open_lines("") == []
    assert todo.listing("")["open_count"] == 0


def test_open_lines_are_the_words_only_and_can_be_capped():
    assert todo.open_lines(LIST) == ["Water the plants", "Fix the gate", "Call the plumber"]
    assert todo.open_lines(LIST, 2) == ["Water the plants", "Fix the gate"]


# ------------------------------------------------------------------ changing it

def unknown(text):
    """Every line that is not a checkbox line, in order."""
    return [ln for ln in text.split("\n") if not todo._ITEM.match(ln)]


def test_adding_goes_under_the_last_open_one_and_touches_nothing_else():
    after = todo.add(LIST, "  Order   gravel ", "Dec 27")
    lines = after.split("\n")
    assert lines[lines.index("* [ ] Call the plumber") + 1] == "- [ ] Order gravel (added Dec 27)"
    assert unknown(after) == unknown(LIST)
    assert [ln for ln in after.split("\n") if ln != "- [ ] Order gravel (added Dec 27)"] == LIST.split("\n")


def test_adding_to_nothing_makes_the_file_with_both_headings_once_ticked():
    text = todo.add("", "Buy milk", "Dec 27")
    assert text == "# To-do\n\n## Open\n- [ ] Buy milk (added Dec 27)\n"
    text = todo.tick(text, ident(text, "Buy milk"), True, "Dec 28")
    assert text == "# To-do\n\n## Open\n\n## Done\n- [x] Buy milk (added Dec 27, done Dec 28)\n"


def test_adding_to_a_file_with_no_headings_keeps_what_is_there():
    text = todo.add("my notes\n- [ ] Old one\n", "New one", "Dec 27")
    assert text == "my notes\n- [ ] Old one\n\n## Open\n- [ ] New one (added Dec 27)\n"


def test_adding_when_only_done_exists_puts_open_above_it():
    text = todo.add("## Done\n- [x] Old\n", "New", "Dec 27")
    assert text == "## Open\n- [ ] New (added Dec 27)\n\n## Done\n- [x] Old\n"


def test_ticking_moves_the_line_to_the_top_of_done_with_the_date_and_its_notes():
    after = todo.tick(LIST, ident(LIST, "Fix the gate"), True, "Dec 27")
    lines = after.split("\n")
    at = lines.index("## Done")
    assert lines[at + 1:at + 4] == ["- [x] Fix the gate (Dec 21, done Dec 27)", "  - the hinge is in the shed", "- [x] Buy seeds (added Dec 10, done Dec 12)"]
    assert "- [ ] Fix the gate (Dec 21)" not in lines
    assert sorted(unknown(after)) == sorted(unknown(LIST))  # every other line is still there, as written
    assert [it["text"] for it in todo.parse(after) if not it["done"]] == ["Water the plants", "Call the plumber"]


def test_ticking_a_line_with_no_date_adds_one_and_keeps_its_bullet():
    after = todo.tick(LIST, ident(LIST, "Call the plumber"), True, "Dec 27")
    assert "* [x] Call the plumber (done Dec 27)" in after.split("\n")


def test_unticking_puts_it_back_at_the_end_of_open_without_the_done_date():
    after = todo.tick(LIST, ident(LIST, "Buy seeds"), False)
    lines = after.split("\n")
    assert lines[lines.index("* [ ] Call the plumber") + 1] == "- [ ] Buy seeds (added Dec 10)"
    assert not [it for it in todo.parse(after) if it["done"]]


def test_tick_then_untick_gives_back_the_same_to_dos():
    there = todo.tick(LIST, ident(LIST, "Water the plants"), True, "Dec 27")
    back = todo.tick(there, ident(there, "Water the plants"), False)
    assert sorted(ln for ln in back.split("\n") if ln) == sorted(ln for ln in LIST.split("\n") if ln)


def test_ticking_what_is_already_ticked_changes_nothing():
    assert todo.tick(LIST, ident(LIST, "Buy seeds"), True, "Dec 27") == LIST


def test_editing_changes_the_words_and_keeps_place_tick_and_date():
    after = todo.edit(LIST, ident(LIST, "Water the plants"), "Water the ferns")
    assert after == LIST.replace("- [ ] Water the plants (added Dec 20)", "- [ ] Water the ferns (added Dec 20)")
    done = todo.edit(LIST, ident(LIST, "Buy seeds"), "Buy bulbs")
    assert "- [x] Buy bulbs (added Dec 10, done Dec 12)" in done


def test_removing_takes_the_line_and_what_hangs_under_it():
    after = todo.remove(LIST, ident(LIST, "Fix the gate"))
    assert after == LIST.replace("- [ ] Fix the gate (Dec 21)\n  - the hinge is in the shed\n", "")


def test_a_line_that_is_gone_is_a_key_error_for_every_change():
    for change in (lambda: todo.tick(LIST, "nope"), lambda: todo.edit(LIST, "nope", "x"), lambda: todo.remove(LIST, "nope")):
        with pytest.raises(KeyError):
            change()


def test_caps_on_one_to_do():
    assert todo.clean("- [ ] pasted  line\nwith a break") == "pasted line with a break"
    for bad in ("", "   ", "- [ ] ", "x" * (todo.TEXT_MAX + 1)):
        with pytest.raises(ValueError):
            todo.clean(bad)
    assert todo.clean("x" * todo.TEXT_MAX)
    with pytest.raises(ValueError):
        todo.add(LIST, "x" * (todo.TEXT_MAX + 1))
    with pytest.raises(ValueError):
        todo.edit(LIST, ident(LIST, "Buy seeds"), " ")


def test_the_date_is_written_the_same_in_any_language():
    assert todo.day(time.mktime((2026, 12, 7, 12, 0, 0, 0, 0, -1))) == "Dec 7"


# ------------------------------------------------------------------ the engine: one file, in the workspace

def test_the_list_lives_beside_the_soul_file(engine):
    assert engine.todo_file() == engine.context_file(HOME).with_name("todo.md")
    assert engine.todos() == {"open": [], "done": [], "open_count": 0, "done_count": 0}  # no file yet
    assert not engine.todo_file().exists()  # and reading never makes one


def test_engine_changes_write_the_file(engine):
    engine.change_todo("add", text="Buy milk")
    out = engine.change_todo("add", text="Post the letter")
    assert [it["text"] for it in out["open"]] == ["Buy milk", "Post the letter"]
    out = engine.change_todo("tick", out["open"][0]["id"])
    assert [it["text"] for it in out["done"]] == ["Buy milk"] and out["open_count"] == 1
    text = engine.todo_file().read_text()
    assert f"- [x] Buy milk (added {todo.day()}, done {todo.day()})" in text
    assert engine.todo_lines() == ["Post the letter"]
    assert not [f for f in engine.home_cwd.iterdir() if f.name != "todo.md"]  # no temp file left behind


def test_engine_keeps_the_rest_of_their_file(engine):
    write(engine)
    engine.change_todo("add", text="Order gravel")
    assert [ln for ln in engine.todo_file().read_text().split("\n") if "Order gravel" not in ln] == LIST.split("\n")


def test_a_linked_file_is_left_alone(engine, tmp_path):
    secret = tmp_path / "elsewhere.md"
    secret.write_text("- [ ] not for the app\n")
    engine.todo_file().symlink_to(secret)
    with pytest.raises(ValueError):
        engine.todos()
    with pytest.raises(ValueError):
        engine.change_todo("add", text="x")
    assert secret.read_text() == "- [ ] not for the app\n"
    assert engine.todo_lines() == []


def test_a_file_too_long_is_not_opened_or_written(engine):
    write(engine, "- [ ] a\n" + "x" * todo.FILE_MAX)
    before = engine.todo_file().read_text()
    with pytest.raises(ValueError):
        engine.todos()
    with pytest.raises(ValueError):
        engine.change_todo("add", text="one more")
    assert engine.todo_file().read_text() == before


def test_a_full_list_takes_no_more(engine):
    write(engine, "## Open\n" + ("- [ ] " + "y" * 490 + "\n") * 402)
    before = engine.todo_file().read_text()
    assert len(before) < todo.FILE_MAX
    with pytest.raises(ValueError, match="full"):
        engine.change_todo("add", text="z" * 500)
    assert engine.todo_file().read_text() == before


def test_a_long_list_is_shown_cut_and_counted(engine):
    write(engine, "## Open\n" + "".join(f"- [ ] task {i}\n" for i in range(todo.SHOWN_MAX + 20)))
    out = engine.todos()
    assert len(out["open"]) == todo.SHOWN_MAX and out["open_count"] == todo.SHOWN_MAX + 20


# ------------------------------------------------------------------ the app's door

async def test_api_needs_sign_in(engine, aiohttp_client):
    write(engine)
    app = WebApp(engine, engine.home)
    client = await aiohttp_client(app.build())
    for method, path in (("get", "/api/tasks"), ("post", "/api/tasks/todos"), ("patch", "/api/tasks/todos/x"), ("delete", "/api/tasks/todos/x")):
        r = await getattr(client, method)(path, **({} if method in ("get", "delete") else {"json": {"text": "x", "done": True}}))
        assert r.status == 401, (method, path)
    wrong = await client.get("/api/tasks", headers={"Authorization": "Bearer nope"})
    assert wrong.status == 401
    assert engine.todo_file().read_text() == LIST
    ok = await client.get("/api/tasks", headers={"Authorization": f"Bearer {app.token}"})
    assert ok.status == 200


async def test_api_empty_states(engine, aiohttp_client):
    client = await signed_in(engine, aiohttp_client)
    r = await (await client.get("/api/tasks")).json()
    assert r == {"open": [], "done": [], "open_count": 0, "done_count": 0, "running": [], "paused": [], "scheduled": []}


async def test_api_add_tick_edit_delete(engine, aiohttp_client):
    client = await signed_in(engine, aiohttp_client)
    r = await (await client.post("/api/tasks/todos", json={"text": "Buy milk"})).json()
    r = await (await client.post("/api/tasks/todos", json={"text": "Post the letter"})).json()
    assert [it["text"] for it in r["open"]] == ["Buy milk", "Post the letter"] and "running" in r
    milk = r["open"][0]["id"]
    r = await (await client.patch(f"/api/tasks/todos/{milk}", json={"text": "Buy oat milk"})).json()
    assert r["open"][0]["text"] == "Buy oat milk"
    r = await (await client.patch(f"/api/tasks/todos/{r['open'][0]['id']}", json={"done": True})).json()
    assert [it["text"] for it in r["done"]] == ["Buy oat milk"] and r["open_count"] == 1
    r = await (await client.patch(f"/api/tasks/todos/{r['done'][0]['id']}", json={"done": False})).json()
    assert [it["text"] for it in r["open"]] == ["Post the letter", "Buy oat milk"] and r["done_count"] == 0
    r = await (await client.delete(f"/api/tasks/todos/{r['open'][0]['id']}")).json()
    assert [it["text"] for it in r["open"]] == ["Buy oat milk"]
    assert "Post the letter" not in engine.todo_file().read_text()


async def test_api_refusals(engine, aiohttp_client):
    write(engine)
    client = await signed_in(engine, aiohttp_client)
    for body in ({"text": ""}, {"text": "x" * (todo.TEXT_MAX + 1)}, {}):
        assert (await client.post("/api/tasks/todos", json=body)).status == 400
    assert (await client.post("/api/tasks/todos", data="x" * (TODO_BODY_MAX + 1))).status == 413
    known = ident(LIST, "Water the plants")
    assert (await client.patch(f"/api/tasks/todos/{known}", json={})).status == 400
    assert (await client.patch(f"/api/tasks/todos/{known}", json={"text": "  "})).status == 400
    gone = await client.patch("/api/tasks/todos/0000000000", json={"done": True})
    assert gone.status == 404 and len((await gone.json())["open"]) == 3  # says so, and sends the list as it now is
    assert (await client.delete("/api/tasks/todos/0000000000")).status == 404
    assert (await client.delete("/api/tasks/todos/..%2FSOUL.md")).status == 404  # an id is never a path
    assert engine.todo_file().read_text() == LIST


async def test_api_says_why_when_the_file_cannot_be_opened(engine, aiohttp_client, tmp_path):
    (tmp_path / "other.md").write_text("- [ ] x\n")
    engine.todo_file().symlink_to(tmp_path / "other.md")
    client = await signed_in(engine, aiohttp_client)
    r = await (await client.get("/api/tasks")).json()
    assert r["open"] == [] and "plain file" in r["error"] and r["running"] == []
    assert (await client.post("/api/tasks/todos", json={"text": "y"})).status == 400


async def test_card_lists_what_ken_is_doing(engine, aiohttp_client):
    """Running and waiting jobs, paused ones, and the scheduled jobs that fall on today: all from what Ken already keeps."""
    now = time.time()
    rows = (("r1", "Research trains", "running", "reading timetables", 0), ("r2", "Sort photos", "queued", "", 0),
            ("r3", "Long report", "paused", "", now + 3600), ("r4", "Old job", "done", "", 0))
    for rid, title, status, activity, resume_at in rows:
        engine.db.execute("INSERT INTO runs (id, project, title, prompt, source, status, created, started, activity, resume_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                          (rid, HOME, title, "a private brief", "you", status, now - 600, now - 300, activity, resume_at))
    jobs = [{"name": "morning-brief", "time": "07:00", "on": True, "today": True, "agent": "", "agent_name": "", "summary": "s"},
            {"name": "weekly", "time": "06:00", "on": True, "today": False, "agent": "", "agent_name": "", "summary": "s"},
            {"name": "early", "time": "05:30", "on": True, "today": True, "agent": "", "agent_name": "", "summary": "s"},
            {"name": "off", "time": "09:00", "on": False, "today": True, "agent": "", "agent_name": "", "summary": "s"}]
    client = await signed_in(engine, aiohttp_client, jobs=(lambda: jobs, None))
    r = await (await client.get("/api/tasks")).json()
    assert [(x["id"], x["status"]) for x in r["running"]] == [("r1", "running"), ("r2", "queued")]
    assert r["running"][0]["activity"] == "reading timetables"
    assert [x["id"] for x in r["paused"]] == ["r3"] and r["paused"][0]["resume_at"] > now
    assert [j["name"] for j in r["scheduled"]] == ["early", "morning-brief"]
    assert "private brief" not in json.dumps(r)  # a job's brief stays out of the list


# ------------------------------------------------------------------ the phone: /todo and /jobs, the brief, the rules

import bot  # noqa: E402


@pytest.fixture
def ken(engine, monkeypatch):
    """bot's commands on a throwaway engine."""
    monkeypatch.setattr(bot, "ENGINE", engine)
    return engine


class Said:
    def __init__(self):
        self.texts = []
        self.effective_message = self

    async def reply_text(self, text, **kw):
        self.texts.append(text)


def test_todo_command_shows_open_ones_as_plain_lines(ken):
    write(ken)
    assert bot.todo_text() == "To do (3):\n• Water the plants\n• Fix the gate\n• Call the plumber"
    assert "|" not in bot.todo_text() and "[ ]" not in bot.todo_text()


def test_todo_command_with_nothing_to_do(ken):
    assert bot.todo_text().startswith("Nothing on your to-do list.")
    write(ken, "## Open\n\n## Done\n- [x] All of it (done Dec 1)\n")
    assert bot.todo_text().startswith("Nothing on your to-do list.")


def test_todo_command_shows_every_open_one_however_many(ken):
    """It used to stop at 40 and say "and N more": the one left off was the one they were looking for."""
    write(ken, "".join(f"- [ ] task {i}\n" for i in range(45)))
    assert bot.todo_text().split("\n") == ["To do (45):", *(f"• task {i}" for i in range(45))]


def test_jobs_command_lists_running_waiting_and_paused(ken):
    assert bot.jobs_text() == "Nothing is running in the background right now."
    now = time.time()
    for rid, title, status, activity, started in (("a", "Research trains", "running", "reading timetables", now - 12 * 60),
                                                  ("b", "Sort photos", "queued", "", None), ("c", "Old job", "done", "", now)):
        ken.db.execute("INSERT INTO runs (id, project, title, prompt, source, status, created, started, activity) VALUES (?,?,?,?,?,?,?,?,?)",
                       (rid, HOME, title, "brief", "you", status, now - 900, started, activity))
    ken.db.execute("INSERT INTO runs (id, project, title, prompt, source, status, created, resume_at) VALUES ('d', ?, 'Long report', 'brief', 'you', 'paused', ?, ?)",
                   (HOME, now - 900, now + 60))
    text = bot.jobs_text()
    assert text.split("\n\n") == [
        "Running now (1):\n• Research trains · 12 min · reading timetables",
        "Waiting to start (1):\n• Sort photos",
        "Paused at a usage limit (1):\n• Long report · resumes at " + __import__("joblogs").when(now + 60),
    ]
    assert "Old job" not in text


async def test_commands_answer_only_their_person(ken, monkeypatch):
    write(ken)
    monkeypatch.setattr(bot, "authorized", lambda update: True)
    said = Said()
    await bot.cmd_todo(said, None)
    await bot.cmd_jobs(said, None)
    assert said.texts == [bot.todo_text(), bot.jobs_text()]
    monkeypatch.setattr(bot, "authorized", lambda update: False)
    stranger = Said()
    await bot.cmd_todo(stranger, None)
    await bot.cmd_jobs(stranger, None)
    assert stranger.texts == []


async def test_a_long_list_goes_out_as_several_messages_cut_between_lines(ken, monkeypatch):
    """Telegram refuses a message over 4,096 characters: /todo with long to-dos sent nothing at all."""
    tasks = [f"task {i}: " + "a long thing to remember " * 8 for i in range(60)]
    write(ken, "".join(f"- [ ] {t}\n" for t in tasks))
    assert len(bot.todo_text()) > 2 * 4096
    monkeypatch.setattr(bot, "authorized", lambda update: True)
    said = Said()
    await bot.cmd_todo(said, None)
    assert len(said.texts) > 2 and all(0 < len(t) <= 4096 for t in said.texts)
    assert "\n".join(said.texts) == bot.todo_text()  # nothing lost, and no to-do cut in half
    assert [ln for t in said.texts for ln in t.split("\n")] == ["To do (60):", *(f"• {t.strip()}" for t in tasks)]  # all 60 arrive


async def test_many_jobs_go_out_as_several_messages_too(ken, monkeypatch):
    now = time.time()
    for i in range(60):
        ken.db.execute("INSERT INTO runs (id, project, title, prompt, source, status, created) VALUES (?,?,?,?,?,?,?)",
                       (f"r{i}", HOME, f"job {i} " + "with a long title " * 6, "brief", "you", "queued", now + i))
    assert len(bot.jobs_text()) > 4096
    monkeypatch.setattr(bot, "authorized", lambda update: True)
    said = Said()
    await bot.cmd_jobs(said, None)
    assert len(said.texts) > 1 and all(len(t) <= 4096 for t in said.texts)
    assert "\n".join(said.texts) == bot.jobs_text()


def test_commands_are_registered_like_the_others():
    source = Path(bot.__file__).read_text()
    assert '("todo", cmd_todo), ("jobs", cmd_jobs)' in source
    assert '("todo", "Your to-do list")' in source and '("jobs", "What Ken is working on in the background")' in source


def test_ken_is_told_to_keep_the_list():
    rules = bot.SYSTEM_PROMPT
    assert str(bot.WORKSPACE / "todo.md") in rules
    for words in ("without being asked", "Never drop", "read the file first", "plain lines"):
        assert words in rules


def test_jobs_fall_on_today_or_not():
    monday, sunday = time.strptime("2026-10-05 12:00", "%Y-%m-%d %H:%M"), time.strptime("2026-10-04 12:00", "%Y-%m-%d %H:%M")
    assert bot.job_on_day({"time": "07:00"}, monday) and bot.job_on_day({"time": "07:00", "days": "daily"}, sunday)
    assert bot.job_on_day({"days": "weekdays"}, monday) and not bot.job_on_day({"days": "weekdays"}, sunday)
    assert bot.job_on_day({"days": "mon,wed"}, monday) and not bot.job_on_day({"days": "mon,wed"}, sunday)
    assert bot.job_on_day({"date": "2026-10-05"}, monday) and not bot.job_on_day({"date": "2026-10-06", "days": "daily"}, monday)


def test_morning_brief_shows_to_dos_and_an_unchanged_one_is_brought_up_to_date(monkeypatch, tmp_path):
    assert "todo.md" in bot.DEFAULT_BRIEF and "at most eight" in bot.DEFAULT_BRIEF
    shipped_before = bot.DEFAULT_BRIEF.replace(bot.BRIEF_TODO_LINE, "")
    assert shipped_before != bot.DEFAULT_BRIEF
    jobs = tmp_path / "jobs.json"
    monkeypatch.setattr(bot, "JOBS_FILE", jobs)
    jobs.write_text(json.dumps([{"name": "morning-brief", "time": "08:15", "prompt": shipped_before}]))
    bot.refresh_default_jobs()
    after = json.loads(jobs.read_text())[0]
    assert after["prompt"] == bot.DEFAULT_BRIEF and after["time"] == "08:15"
    mine = shipped_before + " And the weather in two cities."
    jobs.write_text(json.dumps([{"name": "morning-brief", "time": "07:00", "prompt": mine}]))
    bot.refresh_default_jobs()
    assert json.loads(jobs.read_text())[0]["prompt"] == mine  # one they reworded is theirs
