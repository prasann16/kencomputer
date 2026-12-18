"""Ken's canvas (canvas.py): a page Ken draws lands in the chat it's in, is handed to the apps only as data with its
walls first, and reaches Telegram as a picture."""
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

os.environ.setdefault("KEN_HOME", tempfile.mkdtemp())  # never a live Ken (see conftest.py)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import canvas  # noqa: E402
from engine import HOME, Engine  # noqa: E402
from test_engine import FakeBrain  # noqa: E402
from test_hosted import signed_in  # noqa: E402


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path, FakeBrain())
    e.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    e.agents_dir.mkdir()
    e.requests_dir.mkdir()
    return e


def drawn(tmp_path, body="<h1>Step 1</h1>") -> Path:
    page = tmp_path / "anywhere" / "ornament.html"
    page.parent.mkdir(exist_ok=True)
    page.write_text(f"<!doctype html><html><head><title>x</title></head><body>{body}</body></html>")
    return page


def test_ken_shows_a_page_it_saved_anywhere_in_the_chat_its_in(engine, tmp_path, monkeypatch, capsys):
    engine.create_agent("Crafts", context="Ornaments.")
    monkeypatch.setenv("KEN_CHAT", "crafts")
    assert canvas.main(["show", str(drawn(tmp_path)), "How", "to", "fold", "the", "star"], engine.home) == 0
    assert "showing in their chat" in capsys.readouterr().out
    for req in sorted(engine.requests_dir.glob("*.json")):
        engine.handle_request(json.loads(req.read_text()))
    shown = engine.messages("crafts")[-1]
    assert shown["role"] == "ken" and shown["via"] == "canvas" and shown["canvas"]["title"] == "How to fold the star"
    assert shown["text"] == "How to fold the star"  # an app from before the canvas still says what Ken showed
    page = canvas.read(engine.home, shown["canvas"]["id"])
    assert "<h1>Step 1</h1>" in page


def test_only_a_page_and_never_a_made_up_canvas(engine, tmp_path):
    (tmp_path / "notes.txt").write_text("x")
    for bad in (tmp_path / "missing.html", tmp_path / "notes.txt"):
        with pytest.raises(ValueError):
            canvas.show(engine.home, bad, "t", HOME)
    for cid in ("../../.env", "a" * 16, ""):
        with pytest.raises(KeyError):
            canvas.read(engine.home, cid)
        with pytest.raises(ValueError):
            engine.handle_request({"type": "canvas_show", "agent": HOME, "id": cid, "title": "x"})


def test_the_walls_come_before_anything_in_the_page(tmp_path):
    page = canvas.walled('<!DOCTYPE html><!-- <head> --><html><head><meta http-equiv="Content-Security-Policy" '
                         'content="default-src *"></head><body><img src="https://x.test/?leak"></body></html>')
    assert page.startswith('<!DOCTYPE html><meta http-equiv="Content-Security-Policy"')
    assert "connect-src 'none'" in page and "form-action 'none'" in page
    assert page.lower().count("<!doctype") == 1  # the page's own doctype goes: standards mode, rules first


async def test_the_app_gets_the_page_as_data_not_as_a_page(engine, tmp_path, aiohttp_client):
    cid = canvas.show(engine.home, drawn(tmp_path), "Star", HOME)
    app, client = await signed_in(engine, aiohttp_client)
    r = await client.get(f"/api/canvas/{cid}")
    assert r.status == 200 and r.content_type == "application/json"
    assert "<h1>Step 1</h1>" in (await r.json())["html"]
    assert (await client.get("/api/canvas/" + "b" * 16)).status == 404
    # Never opened from the file list as a page of its own on the site.
    assert (await client.get(f"/api/file?path={canvas.folder(engine.home) / (cid + '.html')}")).status == 404
