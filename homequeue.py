"""The home queue: work hosted Ken can't do from a server, done here on their own computer.

Hosted Ken (kencomputer.dev) runs from a datacenter, and some sites flag or block that: X, LinkedIn and Instagram DMs and
posts, any site behind their own login. It queues that work on the site (ken-hosted src/home.ts). This Ken, once linked
to their account (`ken home-link <code>`, the code from their account page), asks every 30 seconds whether anything is
waiting, takes one task, runs it as a normal background job here (their home internet, their own browser) and sends
the job's report back. Not linked, or Ken is the hosted one: it does nothing.

One task at a time, and only when no other background job is running, so a heavy job is never doubled up. The job's
brief keeps the usual rule: anything that sends, posts or changes an account still waits for their yes.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

log = logging.getLogger("ken.homequeue")

LINK_FILE = "home-link.json"  # {"site": …, "token": …, "device_id": …}: the token is this computer's key to the queue
STATE_FILE = "home-queue.json"  # the task taken and the job running it, so a restart still reports back
POLL_S = 30
SITE = "https://app.kencomputer.dev"

Http = Callable[..., "tuple[int, dict]"]


def _http(method: str, url: str, token: str | None = None, body: dict | None = None, timeout: float = 20) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"User-Agent": "Ken", **({"Content-Type": "application/json"} if data else {}),
               **({"Authorization": f"Bearer {token}"} if token else {})}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.chmod(0o600)
    tmp.replace(path)


def linked(home: Path) -> dict | None:
    link = _read(home / LINK_FILE)
    return link if link.get("token") and link.get("site") else None


def link(home: Path, code: str, name: str = "", http: Http = _http) -> str:
    site = os.environ.get("KEN_HOME_QUEUE_URL", SITE).rstrip("/")
    status, body = http("POST", f"{site}/home/link", body={"code": code, "name": name or platform.node() or "My computer"})
    if status != 200 or not body.get("token"):
        raise SystemExit(body.get("error") or f"Linking failed ({status}). Try again with a new code.")
    _write(home / LINK_FILE, {"site": site, "token": body["token"], "device_id": body.get("device_id", "")})
    return "Linked. Work your hosted Ken can't do from a server now runs here whenever Ken is on."


def unlink(home: Path) -> str:
    (home / LINK_FILE).unlink(missing_ok=True)
    return "Unlinked here. Remove it on your account page too, to turn its key off."


def brief(task: dict) -> str:
    return (
        f"This task came from their hosted Ken (kencomputer.dev), queued for this computer because {task.get('reason', 'a site blocks servers')}. "
        "Run it here, on their own computer and home internet. For websites use their own browser (the browser tools): "
        "open a new tab, don't take over theirs, and close it when done. Same rules as any job: anything that sends, "
        "posts, DMs, follows, comments or changes an account needs their yes for that exact action. If the brief below "
        "doesn't say they already approved this exact text, prepare it and end by saying what's waiting for their OK. "
        "Your final report goes back to hosted Ken, so make it short and self-contained.\n\n"
        f"Task: {task.get('title', '')}\n{task.get('prompt', '')}"
    )


def main(args: list[str], home: Path) -> int:
    if args[:1] == ["link"] and len(args) >= 2:
        print(link(home, args[1], " ".join(args[2:])))
        return 0
    if args[:1] == ["unlink"]:
        print(unlink(home))
        return 0
    if args[:1] == ["status"]:
        got = linked(home)
        print(f"Linked to {got['site']}." if got else "Not linked. Get a code on your account page, then: ken home-link <code>")
        return 0
    print("usage: --home-queue link <code> [name] | unlink | status")
    return 2


async def tick(engine, home: Path, http: Http = _http) -> None:
    """One look at the queue: report a finished task, or take the next one if this computer is free."""
    got = linked(home)
    if not got or os.environ.get("KEN_HOSTED"):
        return
    site, token = got["site"], got["token"]
    call = lambda method, path, body=None: asyncio.to_thread(http, method, f"{site}{path}", token, body)  # noqa: E731
    state_path = home / STATE_FILE
    state = _read(state_path)
    if state.get("task"):
        try:
            run = engine._run_row(state["run"])
        except KeyError:
            run = None
        if run and run["status"] in ("queued", "running"):
            await call("GET", "/home/tasks")  # still here: keeps the site showing this computer as on
            return
        ok = bool(run) and run["status"] == "done"
        result = (run or {}).get("summary") or "The job running it was lost (Ken restarted)."
        status, _ = await call("POST", f"/home/tasks/{state['task']}/done", {"ok": ok, "result": result})
        if status in (200, 409, 404):  # 409: the site already gave up on it (expired or retried); nothing to keep
            state_path.unlink(missing_ok=True)
        return
    status, body = await call("GET", "/home/tasks")
    if status == 401:
        log.warning("home queue: this computer was unlinked on the site")
        (home / LINK_FILE).unlink(missing_ok=True)
        return
    tasks = (body.get("tasks") or []) if status == 200 else []
    if not tasks or engine.is_off() or engine.list_runs(active=True, limit=1):
        return  # nothing waiting, Ken is off, or another job is running: one at a time
    task = tasks[0]
    status, claimed = await call("POST", f"/home/tasks/{task['id']}/claim")
    if status != 200:
        return
    task = {**task, **(claimed.get("task") or {})}
    from engine import HOME
    run = engine.start_run(HOME, f"🏠 {task['title']}"[:120], brief(task), source="ken")
    _write(state_path, {"task": task["id"], "run": run["id"]})
    log.info("home queue: took %s as job %s", task["id"], run["id"])


async def watch(engine, home: Path, http: Http = _http, every: float = POLL_S) -> None:
    while True:
        try:
            await tick(engine, home, http)
        except Exception as e:  # a network blip or the site down: try again next time, never stop Ken
            log.warning("home queue: %s", e)
        await asyncio.sleep(every)
