"""The Ken stick: a small device that sends what they said over Wi-Fi and speaks Ken's answer. Its door on this
computer opens only once a stick is set up, only for this network, only with the key the stick was given over USB.
Set-up is one click in the app; the Wi-Fi password goes to the stick and is kept nowhere here. The stick in these
tests is a stand-in (tests/stick_sim.py) that talks the way the real one does; no USB device is ever opened."""

import asyncio
import json
import logging
import os
import socket
import stat
import sys
from pathlib import Path

import pytest

os.environ.setdefault("KEN_HOME", __import__("tempfile").mkdtemp())  # never a live Ken (see conftest.py)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import stick  # noqa: E402
import stick_setup  # noqa: E402
from engine import HOME, WHERE, Engine  # noqa: E402
from stick_sim import SimStick  # noqa: E402
from test_engine import FakeBrain  # noqa: E402
from web import WebApp  # noqa: E402

SAID = b"\x01\x02" * 16000  # two seconds of "sound"
PASSWORD = "right-password"


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path, FakeBrain())
    e.configure_home(tmp_path / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
    e.home_cwd.mkdir()
    e.agents_dir.mkdir()
    return e


@pytest.fixture
def quiet(monkeypatch):
    """No real voice and a port of its own: tests never run `say` or take the stick's real port."""
    spoken = []

    async def speak(text):
        spoken.append(text)
        return b"\x05\x00" * 800

    with socket.socket() as s:
        s.bind(("", 0))
        port = s.getsockname()[1]
    monkeypatch.setattr(stick, "speak", speak)
    monkeypatch.setattr(stick, "PORT", port)
    monkeypatch.setattr(stick_setup, "wifi_names", lambda: ["Home", "Office"])
    monkeypatch.setattr(stick_setup, "REACH_WAIT", 3)
    monkeypatch.setattr(stick_setup, "PAUSE", 0.02)
    monkeypatch.setattr(stick_setup, "ANSWER_WAIT", 0.5)
    monkeypatch.setenv("KEN_STICK_WRITER", f"{sys.executable} {Path(__file__).parent / 'stick_sim.py'} --write")
    return spoken


@pytest.fixture
async def door(engine, quiet):
    d = stick.Stick(engine, engine.home, lambda path: "what time is it", lambda: True)
    yield d
    await d.stop()
    for t in list(d.turns):
        t.cancel()


async def setup_with(door, sim, monkeypatch):
    monkeypatch.setenv("KEN_STICK_USB", await sim.start())
    changes = []
    s = stick_setup.Setup(door, lambda: changes.append(dict(s.state)))
    s.usb = stick_setup.find()
    return s, changes


async def finish(s):
    await asyncio.wait_for(s.task, 60)
    return s.state


# ------------------------------------------------------------------ the door

async def test_no_stick_no_door(door):
    assert not door.paired() and await door.start() is False and door.runner is None
    assert door.status() == {"paired": False, "listening": False, "problem": "", "heard_from": {}, "sticks": 0}


async def test_the_key_is_kept_for_this_user_only_and_the_door_wants_it(door, aiohttp_client):
    key = door.pair()
    assert door.pair() == key and len(key) >= 24
    assert stat.S_IMODE(door.file.stat().st_mode) == 0o600
    assert await door.start()
    import aiohttp
    async with aiohttp.ClientSession() as s:
        base = f"http://127.0.0.1:{stick.PORT}"
        assert (await s.get(f"{base}/ping")).status == 401
        assert (await s.get(f"{base}/ping", headers={"X-Stick-Key": "wrong"})).status == 401
        assert (await s.post(f"{base}/talk", data=SAID, headers={"X-Stick-Key": key + "x"})).status == 401
        r = await s.get(f"{base}/ping", headers={"X-Stick-Key": key})
        assert r.status == 200 and len((await r.json())["fw"]) == 32
    assert door.status()["heard_from"]["at"]


async def test_only_this_network_may_knock(door):
    from aiohttp.test_utils import make_mocked_request
    door.pair()

    async def ok(request):
        return "in"

    for remote, allowed in (("192.168.1.20", True), ("10.0.0.7", True), ("127.0.0.1", True), ("8.8.8.8", False), ("", False)):
        request = make_mocked_request("GET", "/ping", headers={"X-Stick-Key": door.key()})
        request._transport_peername = (remote, 1234)  # noqa: SLF001
        type(request).remote = property(lambda self: self._transport_peername[0])
        got = await door._guard(request, ok)
        assert (got == "in") is allowed, remote


async def test_a_press_is_a_message_in_the_home_chat_and_the_answer_is_shown_and_spoken(door, engine, quiet):
    sim = SimStick()
    sim.key, sim.ip, sim.port = door.pair(), "127.0.0.1", stick.PORT
    await door.start()
    got = await sim.press(SAID)
    assert got["state"] == "done" and got["heard"] == "what time is it"
    assert got["replies"] == ["did it"] and len(got["sound"]) == 1 and got["sound"][0]
    assert quiet == ["did it"]
    mine, kens = [m for m in engine.messages(HOME) if m.get("via") == "stick"]
    assert (mine["role"], mine["text"]) == ("you", "what time is it") and (kens["role"], kens["text"]) == ("ken", "did it")
    assert WHERE["stick"] in engine.brain.asks[-1]["prompt"]  # Ken is told it was said into the stick: a short answer
    assert not list(engine.home.glob("stick-*"))  # the recording isn't kept


async def test_a_press_sent_twice_is_one_question(door, engine):
    import aiohttp
    key = door.pair()
    await door.start()
    head = {"X-Stick-Key": key, "X-Take": "abc-1"}
    async with aiohttp.ClientSession() as s:
        first = await (await s.post(f"http://127.0.0.1:{stick.PORT}/talk", data=SAID, headers=head)).json()
        again = await (await s.post(f"http://127.0.0.1:{stick.PORT}/talk", data=SAID, headers=head)).json()
        short = await s.post(f"http://127.0.0.1:{stick.PORT}/talk", data=b"\0" * 100, headers={"X-Stick-Key": key})
    assert first["id"] == again["id"] and short.status == 422
    await asyncio.gather(*door.turns)
    assert len([m for m in engine.messages(HOME) if m["role"] == "you"]) == 1


async def test_a_new_press_stops_speech_for_the_one_before(door, quiet):
    door.pair()
    await door.start()
    old = {"take": "a-1", "muted": False, "made": __import__("time").time()}
    door.presses["old"] = old
    sim = SimStick()
    sim.key, sim.ip, sim.port = door.key(), "127.0.0.1", stick.PORT
    await sim.press(SAID, dry=True)
    assert old["muted"] is True


async def test_a_dry_press_says_back_what_it_heard_and_never_reaches_the_chat(door, engine):
    sim = SimStick()
    sim.key, sim.ip, sim.port = door.pair(), "127.0.0.1", stick.PORT
    await door.start()
    got = await sim.press(SAID, dry=True)
    assert got["replies"] == ["I heard: what time is it"] and engine.messages(HOME) == []


async def test_the_stick_says_why_when_ken_cannot_answer(engine, quiet):
    for transcribe, connected, why in ((lambda p: "", lambda: True, "make out the words"), (lambda p: "hi", lambda: False, "Connect Claude or ChatGPT"),
                                       (None, lambda: True, "Voice isn't set up")):
        d = stick.Stick(engine, engine.home, transcribe, connected)
        sim = SimStick()
        sim.key, sim.ip, sim.port = d.pair(), "127.0.0.1", stick.PORT
        await d.start()
        got = await sim.press(SAID)
        await d.stop()
        assert got["state"] == "error" and why in got["error"], got
    assert engine.messages(HOME) == []


def test_the_screen_gets_plain_text():
    assert stick.for_screen("**Done.** See [the page](https://x.y/z) — it’s `fine` 🙂") == "Done. See the page - it's fine"
    assert stick.for_screen("Cláudia said olá") == "Claudia said ola"
    assert stick.sentences("It is four o'clock. You have two things left today. Bye") == ["It is four o'clock.", "You have two things left today.", "Bye"]


# ------------------------------------------------------------------ set-up over USB

def test_the_program_that_goes_on_the_stick_is_here_and_is_for_its_chip():
    cmd = stick_setup.write_command("/dev/cu.test")
    assert cmd[cmd.index("--before") + 1] == "no-reset" and cmd[cmd.index("--chip") + 1] == "esp32s3"
    at = {cmd[i + 1].rsplit("/", 1)[-1]: cmd[i] for i in range(len(cmd) - 1) if cmd[i].startswith("0x")}
    assert at == {"bootloader.bin": "0x0", "partitions.bin": "0x8000", "boot_app0.bin": "0xe000", "firmware.bin": "0x10000"}
    for name in at:
        assert (stick.PROGRAM / name).is_file(), name
    image = (stick.PROGRAM / "firmware.bin").read_bytes()
    assert image[0] == 0xE9 and int.from_bytes(image[12:14], "little") == 9  # an ESP32-S3 program
    assert (stick.PROGRAM / "bootloader.bin").read_bytes()[0] == 0xE9


def test_looking_for_a_stick_can_be_switched_off_or_pointed_at_a_stand_in(monkeypatch):
    assert os.environ["KEN_STICK_USB"] == "off" and stick_setup.find() is None  # every test: no real USB device (conftest.py)
    monkeypatch.setenv("KEN_STICK_USB", "socket://127.0.0.1:1")
    assert stick_setup.find() == {"port": "socket://127.0.0.1:1", "id": "test-stick"}


async def test_a_stick_that_has_kens_program_and_wifi_is_paired_in_one_click(door, monkeypatch):
    sim = SimStick("ken", saved={"Home": PASSWORD})
    s, changes = await setup_with(door, sim, monkeypatch)
    assert s.view()["new"] is True and s.begin() and not s.begin()
    assert (await finish(s))["step"] == "done", s.state
    assert [c["step"] for c in changes] == ["checking", "joining", "done"]
    assert sim.key == door.key() and sim.port == stick.PORT and sim.ip and not any(l.startswith("wifi") for l in sim.lines)
    assert await sim.net() == 3  # the stick really reaches this computer's door with its key
    assert s.view()["new"] is False and s.view()["paired"] is True and door.sticks() == {"test-stick": {"added": door.sticks()["test-stick"]["added"]}}
    assert (await sim.press(SAID))["replies"] == ["did it"]


async def test_a_new_stick_hand_step_program_wifi_then_ready(door, monkeypatch, caplog, engine):
    caplog.set_level(logging.DEBUG)
    sim = SimStick("new")
    s, changes = await setup_with(door, sim, monkeypatch)
    s.begin()
    assert (await finish(s)) == {"step": "hold", "again": False}  # not in its loading mode: their one hand step
    s.begin()
    assert (await finish(s)) == {"step": "hold", "again": True}  # they clicked too early
    sim.mode = "loading"  # they held the button until the light blinked
    s.begin()
    assert (await finish(s)) == {"step": "wifi", "names": ["Home", "Office"]}
    assert sim.mode == "ken" and {"step": "writing", "percent": 100} in changes and {"step": "starting"} in changes
    s.begin({"name": "Home", "password": "wrong-password"})
    state = await finish(s)
    assert state["step"] == "wifi" and "couldn’t join “Home”" in state["problem"] and "wrong-password" not in json.dumps(state)
    s.begin({"name": "Home", "password": PASSWORD})
    assert (await finish(s))["step"] == "done"
    assert sim.nets["Home"] == PASSWORD and sim.key == door.key()
    # The Wi-Fi password went to the stick and nowhere else: not a file in Ken's home, not the log, not what the app is told.
    for f in engine.home.rglob("*"):
        if f.is_file():
            assert PASSWORD.encode() not in f.read_bytes() and b"wrong-password" not in f.read_bytes(), f
    assert PASSWORD not in caplog.text and door.key() not in caplog.text and PASSWORD not in json.dumps(changes)
    assert door.key() not in json.dumps(s.view())


async def test_ready_waits_until_this_computer_has_heard_the_stick_itself(door, monkeypatch):
    sim = SimStick("ken", saved={"Home": PASSWORD})
    s, _ = await setup_with(door, sim, monkeypatch)
    sim.net = lambda: asyncio.sleep(0, 3)  # still says "reached" from the computer it was paired with before, and never knocks here
    s.begin()
    state = await finish(s)
    assert state["step"] == "wifi" and door.sticks() == {}


async def test_a_stick_on_another_network_is_asked_onto_this_one(door, monkeypatch):
    sim = SimStick("ken", saved={"Home": PASSWORD})
    s, _ = await setup_with(door, sim, monkeypatch)
    sim.net = lambda: asyncio.sleep(0, 2)  # on its Wi-Fi, but this computer never answers from there
    s.begin()
    state = await finish(s)
    assert state["step"] == "wifi" and "can’t reach this computer" in state["problem"]


async def test_unplugged_or_not_now_and_the_app_stops_asking(door, monkeypatch):
    sim = SimStick("ken", saved={"Home": PASSWORD})
    s, changes = await setup_with(door, sim, monkeypatch)
    assert s.view()["new"]
    s.not_now()
    assert s.view()["new"] is False and s.view()["usb"] is True
    monkeypatch.setenv("KEN_STICK_USB", "off")
    s.usb = None
    s.begin()
    assert (await finish(s))["step"] == "failed" and "isn’t plugged in" in s.state["problem"]


async def test_forgetting_the_stick_closes_the_door(door):
    key = door.pair()
    await door.start()
    await door.forget()
    assert not door.paired() and door.runner is None and not door.file.exists()
    import aiohttp
    async with aiohttp.ClientSession() as s:
        with pytest.raises(aiohttp.ClientError):
            await s.get(f"http://127.0.0.1:{stick.PORT}/ping", headers={"X-Stick-Key": key})


# ------------------------------------------------------------------ a stick that reaches Ken through the phone app

async def test_a_note_the_phone_app_carried_from_a_stick_gets_the_same_short_answer_rule(engine, aiohttp_client):
    app = WebApp(engine, engine.home)
    app._brain_connected = lambda pid: True
    client = await aiohttp_client(app.build())
    await client.get(f"/login?token={app.token}", allow_redirects=False)

    async def sent(body):
        r = await client.post(f"/api/chats/{HOME}/messages", json=body)
        assert r.status == 200
        await asyncio.gather(*app.bg)
        return (await r.json())["message"]

    mine = await sent({"text": "what time is it", "client_id": "stick-1f-3", "via": "stick"})
    assert mine["via"] == "stick"
    assert WHERE["stick"] in engine.brain.asks[-1]["prompt"]  # told as a stick on Wi-Fi is: one or two short sentences
    assert [m["via"] for m in engine.messages(HOME)] == ["stick", "stick"]  # the chat says where it was said
    # An app from before this, and anything that isn't the stick, is a message like any other.
    for body in ({"text": "hello"}, {"text": "hello", "via": "telegram"}, {"text": "hello", "via": ["stick"]}):
        assert (await sent(body))["via"] == "app"
        assert WHERE["stick"] not in engine.brain.asks[-1]["prompt"] and WHERE["app"] in engine.brain.asks[-1]["prompt"]


async def test_the_phone_app_gets_kens_reply_as_sound_for_the_stick(engine, quiet, aiohttp_client, monkeypatch):
    import base64
    app = WebApp(engine, engine.home)
    client = await aiohttp_client(app.build())
    assert (await client.post("/api/voice/say", json={"text": "hi"})).status == 401
    await client.get(f"/login?token={app.token}", allow_redirects=False)
    assert (await client.post("/api/voice/say", json={"text": "  "})).status == 400
    monkeypatch.setattr(sys, "platform", "darwin")
    got = await (await client.post("/api/voice/say", json={"text": "It is **ten past nine**. Bring a coat, it rains later."})).json()
    assert quiet == ["It is ten past nine.", "Bring a coat, it rains later."]  # plain words, sentence by sentence
    assert got["rate"] == 16000 and [base64.b64decode(p) for p in got["pieces"]] == [b"\x05\x00" * 800] * 2
    # A long reply: the start is read out, as on Wi-Fi; the rest is on the screen and in the chat.
    quiet.clear()
    long = await (await client.post("/api/voice/say", json={"text": "This is one more sentence of it. " * 60})).json()
    assert len(long["pieces"]) == len(quiet) <= stick.PIECES_MAX and sum(map(len, quiet)) < stick.SPEAK_MAX + 40
    monkeypatch.setattr(sys, "platform", "linux")  # a Ken with no voice of its own says so, and the app shows the words only
    assert (await client.post("/api/voice/say", json={"text": "hi"})).status == 501


def test_what_is_read_out_carries_on_where_the_last_reply_stopped():
    assert stick.to_say("One sentence here. And a second one.") == ["One sentence here.", "And a second one."]
    assert stick.to_say("One sentence here.", spoken=stick.SPEAK_MAX) == [] == stick.to_say("One sentence here.", pieces=stick.PIECES_MAX)
    assert len(stick.to_say("A short one here. " * 40, pieces=stick.PIECES_MAX - 3)) == 3


# ------------------------------------------------------------------ the app's side

async def test_the_app_asks_and_sets_up_through_its_own_signed_in_door(engine, door, aiohttp_client, monkeypatch):
    sim = SimStick("ken")
    s, _ = await setup_with(door, sim, monkeypatch)
    app = WebApp(engine, engine.home)
    client = await aiohttp_client(app.build())
    assert (await client.get("/api/stick")).status == 401 and (await client.post("/api/stick", json={"do": "setup"})).status == 401
    await client.get(f"/login?token={app.token}", allow_redirects=False)
    assert await (await client.get("/api/stick")).json() == {}  # a Ken with no USB to look at (in the cloud)
    assert (await client.post("/api/stick", json={"do": "setup"})).status == 400
    app.stick = s
    view = await (await client.get("/api/stick")).json()
    assert view["new"] is True and view["setup"] == {"step": "idle"} and "key" not in view
    await client.post("/api/stick", json={"do": "setup"})
    assert (await finish(s))["step"] == "wifi"
    for bad in ({"do": "wifi", "name": "", "password": "x"}, {"do": "wifi", "name": "Home", "password": "a\tb"},
                {"do": "wifi", "name": "Home", "password": "x" * 64}, {"do": "nope"}):
        assert (await client.post("/api/stick", json=bad)).status == 400, bad
    await client.post("/api/stick", json={"do": "wifi", "name": "Home", "password": PASSWORD})
    assert (await finish(s))["step"] == "done"
    view = await (await client.post("/api/stick", json={"do": "forget"})).json()
    assert view["paired"] is False and view["new"] is True
