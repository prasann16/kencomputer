"""A big file from the browser goes in pieces (web/app.js uploadPieces). Someone's 500 MB video failed halfway
(2026-12-15): a piece that didn't get through was given up on after 6 seconds. Now it is tried again for minutes, from
what Ken already has. The real function runs here in node, against a stand-in for Ken."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs node")

HARNESS = """
// A clock the test moves: waiting between tries takes no real time.
let now = 0;
Date.now = () => now;
globalThis.setTimeout = (fn, ms) => { now += ms; Promise.resolve().then(fn); };
const MB = 1024 * 1024;
const file = { name: 'trip.mp4', size: 100 * MB, slice: (a, b) => ({ from: a, to: Math.min(b, 100 * MB) }) };
const calls = [], shown = [];
let have = 0;
const offline = () => new Error('Can’t reach Ken right now. Check your connection and try again.');
const status = (code, said) => Object.assign(new Error(said), { status: code });
__SCENARIO__
async function api(path, opts = {}) {
  const kind = path.endsWith('/uploads') ? 'start' : path.includes('offset=-1') ? 'ask' : path.includes('/done') ? 'done' : 'piece';
  calls.push(kind === 'piece' ? 'piece@' + opts.body.from / MB : kind);
  const fault = trouble(kind, opts);
  if (fault) throw fault;
  if (kind === 'start') return { id: 'abc' };
  if (kind === 'ask') return { received: have };
  if (kind === 'done') return { saved: ['trip.mp4'] };
  have = opts.body.to;
  return { received: have };
}
__CODE__
uploadPieces('home', file, '?attach=1', (part, waiting) => shown.push(waiting ? 'waiting' : Math.round(part * 100)))
  .then((saved) => ({ saved }), (e) => ({ error: e.message }))
  .then((out) => console.log(JSON.stringify({ ...out, calls, shown, minutes: now / 60000 })));
"""


def run(scenario: str, tmp_path) -> dict:
    js = (WEB / "app.js").read_text()
    code = "const PIECE" + js.split("const PIECE", 1)[1].split("\nfunction sendWithProgress", 1)[0].rsplit("\n//", 1)[0]
    assert "async function uploadPieces" in code
    script = tmp_path / "upload.mjs"
    script.write_text(HARNESS.replace("__SCENARIO__", scenario).replace("__CODE__", code))
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


def test_a_piece_cut_off_halfway_carries_on_from_what_ken_has(tmp_path):
    out = run("""
let fails = 3;
const trouble = (kind, opts) => {
  if (kind === 'piece' && opts.body.from === 32 * MB && fails-- > 0) { have = 40 * MB; return offline(); }
};""", tmp_path)
    assert out["saved"] == ["trip.mp4"]
    assert out["calls"].count("start") == 1  # one upload, never begun again
    assert [c for c in out["calls"] if c.startswith("piece@")] == ["piece@0", "piece@32", "piece@40", "piece@72"]
    assert "waiting" in out["shown"] and out["shown"][-1] == 100  # the page says it's waiting, then carries on


def test_ken_waking_or_restarting_for_a_minute_is_waited_out(tmp_path):
    out = run("""
const trouble = (kind) => (kind !== 'start' && now < 60000 ? status(503, 'Ken is waking up. Try again in a moment.') : null);""", tmp_path)
    assert out["saved"] == ["trip.mp4"] and out["calls"].count("start") == 1
    assert out["minutes"] >= 1


def test_after_five_minutes_of_nothing_it_says_so(tmp_path):
    out = run("const trouble = (kind) => (kind === 'start' ? null : offline());", tmp_path)
    assert out["error"] == "Couldn’t finish uploading trip.mp4. Can’t reach Ken right now. Check your connection and try again."
    assert 5 <= out["minutes"] < 6  # minutes, not 6 seconds; and never for ever


def test_no_room_on_ken_is_said_at_once(tmp_path):
    out = run("const trouble = (kind) => (kind === 'start' ? status(507, 'Not enough space for trip.mp4.') : null);", tmp_path)
    assert out["error"] == "Couldn’t finish uploading trip.mp4. Not enough space for trip.mp4."
    assert out["calls"] == ["start"] and out["minutes"] == 0


def test_the_page_says_when_an_upload_is_waiting():
    js = (WEB / "app.js").read_text()
    assert "Waiting for connection…" in js and "setWaiting(!!waiting)" in js


# ------------------------------------------------------------------ Ken's side of the same upload

async def test_a_big_upload_carries_on_from_what_ken_has_and_keeps_ken_busy_while_a_piece_arrives(tmp_path, aiohttp_client, monkeypatch):
    """What the apps rely on to carry on after a cut, an app closed by the phone, or a Ken restart: Ken says how much
    it has (asked with an empty piece), an upload it doesn't know is a plain 404, and while a piece is arriving Ken
    isn't quiet, so it never restarts for an update in the middle of someone's video."""
    import asyncio
    import os
    import sys
    import tempfile

    os.environ.setdefault("KEN_HOME", tempfile.mkdtemp())  # never a live Ken (see conftest.py)
    sys.path.insert(0, str(WEB.parent))
    import web
    from engine import HOME
    from test_hosted import signed_in
    from test_engine import FakeBrain
    from engine import Engine

    engine = Engine(tmp_path, FakeBrain())
    engine.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    app, client = await signed_in(engine, aiohttp_client)
    base = f"/api/chats/{HOME}/uploads"
    uid = (await (await client.post(base, json={"name": "trip.mp4", "size": 10})).json())["id"]
    assert (await (await client.put(f"{base}/{uid}?offset=0", data=b"01234")).json()) == {"received": 5}
    # "How much do you have?" changes nothing, however often it's asked.
    for _ in range(2):
        assert (await (await client.put(f"{base}/{uid}?offset=-1", data=b"")).json()) == {"received": 5}
    # The same piece sent again (its answer was lost) isn't doubled.
    assert (await (await client.put(f"{base}/{uid}?offset=0", data=b"01234")).json()) == {"received": 5}
    # An upload Ken doesn't have (cleared after a day, or made up): the apps start a new one on any such answer.
    assert (await client.put(f"{base}/{'0' * 16}?offset=-1", data=b"")).status == 404

    # A piece arriving slowly: Ken is in use the whole time.
    seen = []

    async def slowly():
        yield b"56"
        await asyncio.sleep(0.05)
        seen.append((bool(web.UPLOADS), web.quiet_seconds()))
        yield b"789"

    monkeypatch.setattr(web, "LAST_ASKED", web.LAST_ASKED - 1000)  # nobody else has asked for a long time
    assert (await (await client.put(f"{base}/{uid}?offset=5", data=slowly())).json()) == {"received": 10}
    assert seen == [(True, 0.0)] and not web.UPLOADS
    saved = (await (await client.post(f"{base}/{uid}/done?attach=1")).json())["saved"]
    assert (engine.files_dir(HOME) / saved[0]).read_bytes() == b"0123456789"
