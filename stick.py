"""The Ken stick: a small device with one big button, a microphone, a speaker and a tiny screen.

Hold the button, talk, let go. The stick sends the recording here over Wi-Fi; Ken writes down the words (the same
transcription as a voice note), answers in the Home chat like any other message, and hands the answer back as short
text for the screen and speech for the speaker.

The stick talks to its own small door, not the app's: a second port, open only once a stick has been set up, that
takes requests from this network only and only with the key the stick was given over USB (stick_setup.py). The app's
own port stays on this computer, as before.

What the stick's program calls (device/src/main.cpp): /ping, /talk, /poll, /audio, /battery, /fw.
"""
from __future__ import annotations

import array
import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import sys
import tempfile
import time
import unicodedata
import wave
from pathlib import Path
from typing import Callable

from aiohttp import web

log = logging.getLogger("ken.stick")

PORT = int(os.environ.get("KEN_STICK_PORT", "7779"))
PROGRAM = Path(__file__).parent / "device" / "program"   # the stick's program, as shipped with this Ken
RATE = 16000        # the stick records and plays 16 kHz, one channel, 16 bits
SCREEN_MAX = 700    # characters shown on the stick; the whole reply stays in the chat
SPEAK_MAX = 420     # characters spoken; the rest is on the screen and in the chat
PIECES_MAX = 16     # spoken pieces the stick's program keeps for one answer
WAIT = 90           # seconds the stick waits for Ken before it's told the answer will be in the chat
VOICE = os.environ.get("KEN_STICK_VOICE", "")   # a voice from `say -v ?`; unset, the Mac's own chosen voice


def for_screen(text: str, limit: int = SCREEN_MAX) -> str:
    """A reply as the stick can show it: no markdown, no links, plain ASCII (its font has nothing else)."""
    t = re.sub(r"```.*?```", " ", text, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"\1", t)
    t = re.sub(r"https?://\S+", "(link)", t)
    t = re.sub(r"[*_#>]+", "", t)
    t = re.sub(r"^\s*[-•]\s+", "- ", t, flags=re.M)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{2,}", "\n", t).strip()
    for a, b in {"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "...", "€": "EUR ", "£": "GBP ", "\u00a0": " "}.items():
        t = t.replace(a, b)
    t = re.sub(r" {2,}", " ", unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()).strip()
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0] + "... (rest is in the chat)"
    return t


def sentences(text: str) -> list[str]:
    """Whole sentences, so the first one can be spoken while the rest is still being made."""
    out, rest = [], " ".join(text.split())
    while (m := re.match(r"(.{12,}?[.!?][\"')\]]*)\s+", rest)):
        out.append(m.group(1))
        rest = rest[m.end():]
    return out + ([rest] if rest else [])


def to_say(text: str, spoken: int = 0, pieces: int = 0) -> list[str]:
    """The sentences of a reply that are read out, after `spoken` characters in `pieces` pieces already were: the
    start of an answer, not all of a long one (the rest is on the screen and in the chat)."""
    out = []
    for sentence in sentences(for_screen(text, 100000)):
        if spoken >= SPEAK_MAX or pieces + len(out) >= PIECES_MAX:
            break
        spoken += len(sentence)
        out.append(sentence)
    return out


async def speak(text: str) -> bytes:
    """Text as sound the stick plays as it is. The Mac's own voice (`say`): it is on every Mac, needs no download
    and writes straight to a file, so nothing is ever heard on the computer."""
    with tempfile.TemporaryDirectory(prefix="ken-stick-") as d:
        out = Path(d) / "s.wav"
        for voice in dict.fromkeys((VOICE, "", "Samantha")):   # the one asked for, the Mac's own, one every Mac has
            p = await asyncio.create_subprocess_exec(
                "/usr/bin/say", *(["-v", voice] if voice else []), "-o", str(out), f"--data-format=LEI16@{RATE}", text,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            try:
                await asyncio.wait_for(p.wait(), 30)
            except asyncio.TimeoutError:
                p.kill()
                continue
            if p.returncode == 0 and out.exists() and out.stat().st_size > 1000:
                break
        else:
            return b""
        with wave.open(str(out)) as w:
            sound = array.array("h", w.readframes(w.getnframes()))
    if sys.byteorder == "big":
        sound.byteswap()
    peak = max((abs(v) for v in sound), default=0)
    if peak:   # as loud as it goes without clipping: the speaker is tiny
        gain = min(3.0, 29500 / peak)
        sound = array.array("h", (int(v * gain) for v in sound))
    sound.extend([0] * int(RATE * 0.12))   # a breath between sentences
    if sys.byteorder == "big":
        sound.byteswap()
    return sound.tobytes()


class Stick:
    def __init__(self, engine, home: Path, transcribe: Callable[[str], str] | None, connected: Callable[[], bool]) -> None:
        self.engine, self.home, self.transcribe, self.connected = engine, home, transcribe, connected
        self.file = home / "stick.json"
        self.presses: dict[str, dict] = {}
        self.turns: set[asyncio.Future] = set()
        self.runner: web.AppRunner | None = None
        self.problem = ""                 # why the stick's door isn't open, in words for the app
        self.heard_from: dict = {}        # the last sign of life: {"at", "battery", "charging"}
        self.knocked = 0.0                # when a stick last showed the right key at the door
        self.voice = asyncio.Lock()       # one sentence at a time, in the order asked
        self._program = (0.0, "")

    # ------------------------------------------------------------------ pairing
    def _read(self) -> dict:
        try:
            return json.loads(self.file.read_text())
        except (OSError, ValueError):
            return {}

    def _write(self, data: dict) -> None:
        tmp = self.file.with_suffix(".new")
        tmp.write_text(json.dumps(data))
        tmp.chmod(0o600)   # the key is a secret: this user only, like web-token
        tmp.replace(self.file)

    def key(self) -> str:
        return str(self._read().get("key", ""))

    def paired(self) -> bool:
        return bool(self.key())

    def sticks(self) -> dict:
        return self._read().get("sticks") or {}

    def pair(self) -> str:
        """The key a stick is given at set-up. One per computer, made the first time; never logged or shown."""
        data = self._read()
        if not data.get("key"):
            data["key"] = secrets.token_urlsafe(24)
            self._write(data)
        return data["key"]

    def remember(self, usb_id: str) -> None:
        data = self._read()
        data.setdefault("sticks", {})[usb_id or "stick"] = {"added": int(time.time())}
        self._write(data)

    async def forget(self) -> None:
        """Remove the stick: the key is gone, so it can't reach this computer until it's set up again."""
        await self.stop()
        self.file.unlink(missing_ok=True)
        self.heard_from = {}

    def status(self) -> dict:
        return {"paired": self.paired(), "listening": self.runner is not None, "problem": self.problem,
                "heard_from": self.heard_from, "sticks": len(self.sticks())}

    # ------------------------------------------------------------------ the stick's door
    async def start(self) -> bool:
        """Open the door for the stick. Only when one has been set up: nobody else gets a port on their network."""
        if self.runner is not None:
            return True
        if not self.paired():
            return False
        app = web.Application(middlewares=[self._guard], client_max_size=8 * 1024 * 1024)
        app.add_routes([web.get("/ping", self._ping), web.post("/talk", self._talk), web.get("/poll", self._poll),
                        web.get("/audio", self._audio), web.post("/battery", self._battery), web.get("/fw", self._fw)])
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, "0.0.0.0", PORT).start()
        except OSError as e:
            await runner.cleanup()
            self.problem = f"Another program on this computer is using port {PORT}, which the stick needs."
            log.warning("the stick's port %d could not be opened: %s", PORT, e)
            return False
        self.runner, self.problem = runner, ""
        log.info("listening for the stick on port %d", PORT)
        return True

    async def stop(self) -> None:
        runner, self.runner = self.runner, None
        if runner is not None:
            await runner.cleanup()

    @web.middleware
    async def _guard(self, request: web.Request, handler):
        try:
            ip = ipaddress.ip_address(request.remote or "")
            if ip.version == 6 and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            near = ip.is_private or ip.is_loopback or ip.is_link_local
        except ValueError:
            near = False
        if not near:
            return web.json_response({"error": "this network only"}, status=403)
        key = self.key()
        if not key or not secrets.compare_digest(request.headers.get("X-Stick-Key", "").encode(), key.encode()):
            return web.json_response({"error": "wrong key"}, status=401)
        self.knocked = time.time()
        return await handler(request)

    def program_md5(self) -> str:
        """Which program this Ken has for the stick. A stick running another one fetches this (/fw) when left alone."""
        f = PROGRAM / "firmware.bin"
        try:
            changed = f.stat().st_mtime
        except OSError:
            return ""
        if changed != self._program[0]:
            self._program = (changed, hashlib.md5(f.read_bytes()).hexdigest())
        return self._program[1]

    async def _ping(self, request):
        self.heard_from = {**self.heard_from, "at": int(time.time())}
        return web.json_response({"ok": True, "time": int(time.time()), "clock": time.strftime("%H:%M"), "v": 4,
                                  "fw": self.program_md5(), "ai": "ken"})

    async def _fw(self, request):
        f = PROGRAM / "firmware.bin"
        if not f.exists():
            return web.json_response({"error": "nothing offered"}, status=404)
        log.info("the stick is fetching its program (%s)", self.program_md5()[:8])
        return web.Response(body=f.read_bytes(), content_type="application/octet-stream")

    async def _battery(self, request):
        b = await request.json()
        self.heard_from = {"at": int(time.time()), "battery": b.get("pct"), "charging": bool(b.get("chg"))}
        return web.json_response({"ok": True})

    async def _talk(self, request):
        """One press: the whole recording, raw samples. ?dry=1 only says back what was heard (a test: no chat, no AI)."""
        take = request.headers.get("X-Take", "")   # the press's own number, the same on every try of one press
        # A new press: they have moved on from every earlier question. Those answers still finish in the chat, but no
        # more speech is made for them, so the voice is free for this one.
        for p in self.presses.values():
            if not take or p["take"] != take:
                p["muted"] = True
        try:
            pcm = await request.read()
        except Exception as e:   # the stick's Wi-Fi dropped mid-send; it sends the whole recording again by itself
            log.info("a press was cut off on its way here (%s)", type(e).__name__)
            return web.json_response({"error": "dropped"}, status=400)
        try:
            rate = int(request.headers.get("X-Rate", RATE))
        except ValueError:
            rate = RATE
        seconds = round(len(pcm) / 2 / rate, 1)
        if take:   # the same press sent again because its first answer got lost on the way: one question only
            for p in self.presses.values():
                if p["take"] == take:
                    return web.json_response({"id": p["id"], "seconds": seconds})
        if len(pcm) < rate // 2:   # under a quarter second: a slip of the finger
            return web.json_response({"error": "Too short. Hold the button while you talk."}, status=422)
        for k in [k for k, p in self.presses.items() if time.time() - p["made"] > 3600]:
            self.presses.pop(k, None)
        pid = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
        press = self.presses[pid] = {
            "id": pid, "made": time.time(), "take": take, "state": "transcribing", "heard": "", "heard_sent": False,
            "replies": [], "pieces": [], "making": [], "spoken": 0, "error": "", "muted": False,
            "dry": request.query.get("dry") == "1", "speak": request.query.get("speak", "1") != "0", "news": asyncio.Event()}
        scratch = Path(tempfile.mkdtemp(prefix="stick-", dir=self.home))
        with wave.open(str(scratch / "said.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        work = asyncio.ensure_future(self._answer(press, scratch))
        self.turns.add(work)
        work.add_done_callback(self.turns.discard)
        return web.json_response({"id": pid, "seconds": seconds})

    def _tell(self, press: dict, text: str) -> None:
        """One thing Ken said: onto the stick's screen, and spoken sentence by sentence."""
        shown = for_screen(text)
        if not shown:
            return
        press["replies"].append(shown)
        press["news"].set()
        if not press["speak"] or press["muted"]:
            return
        for sentence in to_say(text, press["spoken"], len(press["pieces"])):
            press["spoken"] += len(sentence)
            piece = {"pcm": None}
            press["pieces"].append(piece)
            press["making"].append(asyncio.ensure_future(self._make(press, piece, sentence)))

    async def _make(self, press: dict, piece: dict, sentence: str) -> None:
        try:
            async with self.voice:
                piece["pcm"] = b"" if press["muted"] else await speak(sentence)
        except Exception:
            log.exception("the stick's voice failed")
            piece["pcm"] = b""
        press["news"].set()

    async def _answer(self, press: dict, scratch: Path) -> None:
        import shutil
        from engine import HOME
        try:
            try:
                if self.transcribe is None:
                    raise Sorry("Voice isn't set up on this Ken.")
                try:
                    text = (await asyncio.to_thread(self.transcribe, str(scratch / "said.wav")) or "").strip()
                except (TimeoutError, RuntimeError) as e:
                    raise Sorry(str(e))
            finally:
                shutil.rmtree(scratch, ignore_errors=True)   # the recording isn't kept: the chat has the words
            if not text:
                raise Sorry("I couldn't make out the words. Try again.")
            press["heard"], press["state"] = for_screen(text)[:200], "thinking"
            press["news"].set()
            if press["dry"]:
                self._tell(press, f"I heard: {text}")
            elif self.engine.is_off():
                raise Sorry("Ken is switched off on the computer.")
            elif not self.connected():
                raise Sorry("Connect Claude or ChatGPT in the Ken app first.")
            else:
                async def listener(said: str) -> None:
                    self._tell(press, said)

                # A message like any other, said through the stick: it joins the chat, and Ken's answer comes back here.
                turn = asyncio.ensure_future(self.engine.send_message(HOME, text, via="stick", listener=listener, steer=True))
                self.turns.add(turn)
                turn.add_done_callback(self.turns.discard)
                done, _ = await asyncio.wait({turn}, timeout=WAIT)
                if done:
                    turn.result()
                if not press["replies"]:   # still at work, or it joined work already going on: the chat gets the answer
                    self._tell(press, "Still working on it. The answer will be in the chat.")
            if press["making"]:
                await asyncio.gather(*press["making"])
            press["state"] = "done"
        except Sorry as e:
            press["error"], press["state"] = for_screen(str(e))[:160], "error"
        except Exception:
            log.exception("a press from the stick failed")
            press["error"], press["state"] = "Something went wrong on the computer. Try again.", "error"
        press["news"].set()
        log.info("stick press %s: %s, %d repl%s, %d spoken piece(s)", press["id"], press["state"], len(press["replies"]),
                 "y" if len(press["replies"]) == 1 else "ies", len(press["pieces"]))

    @staticmethod
    def _ready(press: dict) -> int:
        """How many spoken pieces are ready, in order: the stick plays them one after another."""
        n = 0
        for piece in press["pieces"]:
            if piece["pcm"] is None:
                break
            n += 1
        return n

    async def _poll(self, request):
        """Waits (w seconds, at most 10) for something new. n = replies the stick has, a = spoken pieces it has."""
        press = self.presses.get(request.query.get("id", ""))
        if not press:
            return web.json_response({"error": "unknown"}, status=404)
        try:
            have, have_a = int(request.query.get("n", 0)), int(request.query.get("a", 0))
            end = time.time() + min(10.0, max(0.0, float(request.query.get("w", 10))))
        except ValueError:
            return web.json_response({"error": "bad request"}, status=400)
        while True:
            press["news"].clear()
            if (press["state"] in ("done", "error") or len(press["replies"]) > have or self._ready(press) > have_a
                    or (press["heard"] and not press["heard_sent"])):
                break
            try:
                await asyncio.wait_for(press["news"].wait(), max(0.05, end - time.time()))
            except asyncio.TimeoutError:
                break
        press["heard_sent"] = bool(press["heard"])   # their own words go on the screen at once, before the answer
        return web.json_response({"state": press["state"], "heard": press["heard"], "replies": press["replies"][have:],
                                  "n": len(press["replies"]), "error": press["error"], "audio": 0,
                                  "segs": self._ready(press), "route": "home", "muted": press["muted"]})

    async def _audio(self, request):
        """?seg=K: spoken piece K, raw samples."""
        press = self.presses.get(request.query.get("id", ""))
        try:
            k = int(request.query.get("seg", ""))
        except ValueError:
            k = -1
        if not press or not 0 <= k < self._ready(press):
            return web.json_response({"error": "not ready"}, status=404)
        return web.Response(body=press["pieces"][k]["pcm"] or b"", content_type="application/octet-stream")


class Sorry(Exception):
    """Something the stick should show in plain words."""
