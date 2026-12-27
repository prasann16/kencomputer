"""The home queue: work hosted Ken queued for this computer runs here as a background job, and the report goes back."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import homequeue  # noqa: E402

SITE = "https://site.example"


class FakeEngine:
    def __init__(self):
        self.runs: dict[str, dict] = {}
        self.off = False
        self.busy = False

    def is_off(self):
        return self.off

    def list_runs(self, active=None, limit=50):
        return [{"id": "other", "status": "running"}] if self.busy else []

    def start_run(self, pid, title, prompt, source="you"):
        rid = f"r{len(self.runs) + 1}"
        self.runs[rid] = {"id": rid, "project": pid, "title": title, "prompt": prompt, "status": "running", "summary": None}
        return self.runs[rid]

    def _run_row(self, rid):
        if rid not in self.runs:
            raise KeyError(rid)
        return self.runs[rid]


class FakeSite:
    def __init__(self, tasks=None):
        self.tasks = tasks or []
        self.calls: list[tuple] = []
        self.claim_status = 200

    def __call__(self, method, url, token=None, body=None, timeout=20):
        path = url.removeprefix(SITE)
        self.calls.append((method, path, token, body))
        if path == "/home/link":
            return (200, {"token": "kh_secret", "device_id": "d1"}) if body["code"] == "ABCD2345" else (400, {"error": "That code isn't right."})
        if token != "kh_secret":
            return 401, {}
        if path == "/home/tasks":
            return 200, {"tasks": self.tasks}
        if path.endswith("/claim"):
            return self.claim_status, {"task": {"lease_until": 1}}
        if path.endswith("/done"):
            return 200, {"ok": True}
        return 404, {}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("KEN_HOSTED", raising=False)
    monkeypatch.setenv("KEN_HOME_QUEUE_URL", SITE)
    return tmp_path


def run(coro):
    return asyncio.run(coro)


def test_does_nothing_until_linked(home):
    site, engine = FakeSite([{"id": "t1", "title": "DM", "prompt": "DM Sam on X"}]), FakeEngine()
    run(homequeue.tick(engine, home, site))
    assert site.calls == [] and engine.runs == {}


def test_link_keeps_the_token_private_and_a_bad_code_says_so(home):
    site = FakeSite()
    with pytest.raises(SystemExit, match="isn't right"):
        homequeue.link(home, "WRONG123", http=site)
    homequeue.link(home, "ABCD2345", "Laptop", http=site)
    saved = home / homequeue.LINK_FILE
    assert json.loads(saved.read_text())["token"] == "kh_secret"
    assert saved.stat().st_mode & 0o077 == 0
    homequeue.unlink(home)
    assert homequeue.linked(home) is None


def test_takes_one_task_runs_it_and_reports_back(home):
    site, engine = FakeSite([{"id": "t1", "title": "DM Sam", "prompt": "DM Sam on X: thanks", "reason": "X blocks servers"},
                             {"id": "t2", "title": "Post", "prompt": "post on LinkedIn"}]), FakeEngine()
    homequeue.link(home, "ABCD2345", http=site)
    run(homequeue.tick(engine, home, site))
    assert list(engine.runs) == ["r1"]  # one at a time
    job = engine.runs["r1"]
    assert job["title"] == "🏠 DM Sam" and "X blocks servers" in job["prompt"] and "needs their yes" in job["prompt"]
    run(homequeue.tick(engine, home, site))  # still running: nothing new taken, nothing reported
    assert list(engine.runs) == ["r1"] and not [c for c in site.calls if c[1].endswith("/done")]
    job.update(status="done", summary="Drafted the DM; waiting for their OK to send.")
    run(homequeue.tick(engine, home, site))
    assert site.calls[-1] == ("POST", "/home/tasks/t1/done", "kh_secret", {"ok": True, "result": "Drafted the DM; waiting for their OK to send."})
    assert not (home / homequeue.STATE_FILE).exists()


def test_a_failed_or_lost_job_reports_failure(home):
    site, engine = FakeSite([{"id": "t1", "title": "DM", "prompt": "DM on X"}]), FakeEngine()
    homequeue.link(home, "ABCD2345", http=site)
    run(homequeue.tick(engine, home, site))
    engine.runs.clear()  # Ken restarted: the job is gone
    run(homequeue.tick(engine, home, site))
    assert site.calls[-1][1:] == ("/home/tasks/t1/done", "kh_secret", {"ok": False, "result": "The job running it was lost (Ken restarted)."})


def test_waits_while_another_job_runs_or_ken_is_off(home):
    site, engine = FakeSite([{"id": "t1", "title": "DM", "prompt": "DM on X"}]), FakeEngine()
    homequeue.link(home, "ABCD2345", http=site)
    engine.busy = True
    run(homequeue.tick(engine, home, site))
    engine.busy, engine.off = False, True
    run(homequeue.tick(engine, home, site))
    assert engine.runs == {} and not [c for c in site.calls if c[1].endswith("/claim")]


def test_someone_else_took_it(home):
    site, engine = FakeSite([{"id": "t1", "title": "DM", "prompt": "DM on X"}]), FakeEngine()
    homequeue.link(home, "ABCD2345", http=site)
    site.claim_status = 409
    run(homequeue.tick(engine, home, site))
    assert engine.runs == {}


def test_unlinked_on_the_site_forgets_the_key(home):
    site, engine = FakeSite(), FakeEngine()
    homequeue.link(home, "ABCD2345", http=site)
    data = json.loads((home / homequeue.LINK_FILE).read_text())
    (home / homequeue.LINK_FILE).write_text(json.dumps({**data, "token": "kh_revoked"}))
    run(homequeue.tick(engine, home, site))
    assert homequeue.linked(home) is None


def test_hosted_ken_never_polls(home, monkeypatch):
    site, engine = FakeSite([{"id": "t1", "title": "DM", "prompt": "DM on X"}]), FakeEngine()
    homequeue.link(home, "ABCD2345", http=site)
    monkeypatch.setenv("KEN_HOSTED", "1")
    site.calls.clear()
    run(homequeue.tick(engine, home, site))
    assert site.calls == []
