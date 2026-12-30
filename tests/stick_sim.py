"""A stand-in Ken stick, for tests and for trying set-up in the app with no stick on the desk.

It answers on a TCP port the way the real stick answers on USB (the command lines of device/src/main.cpp), and it
reaches Ken's door for the stick over real HTTP the way the stick does over Wi-Fi: /ping with its key, and for a press
/talk, /poll and /audio. No sound is made and no hardware is touched.

    python tests/stick_sim.py [--mode new|loading|ken] [--port 5599] [--wifi "Home=right-password"] [--joined Home]

Then start Ken with KEN_STICK_USB=socket://127.0.0.1:5599 and KEN_STICK_WRITER="python tests/stick_sim.py --write".
Modes: "new" is a stick as bought (another program on it, deaf to Ken's commands), "loading" is that stick after its
power button was held (ready to take a program), "ken" has Ken's program. `--hold-after N` moves new to loading N
seconds after set-up first looks at it, as a person holding the button would.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time

import aiohttp


class SimStick:
    def __init__(self, mode: str = "ken", air: dict | None = None, saved: dict | None = None) -> None:
        self.mode = mode
        self.air = air if air is not None else {"Home": "right-password"}   # the Wi-Fi around it: name -> password
        self.nets: dict[str, str] = dict(saved or {})                        # what the stick has been given
        self.key = self.host = self.ip = ""
        self.port = 7790
        self.seq = 0
        self.server: asyncio.AbstractServer | None = None
        self.url = ""
        self.lines: list[str] = []       # every command line it was sent, for tests
        self.hold_after: float | None = None
        self._looked = 0.0

    async def start(self, port: int = 0) -> str:
        self.server = await asyncio.start_server(self._usb, "127.0.0.1", port)
        self.url = f"socket://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"
        return self.url

    async def stop(self) -> None:
        if self.server:
            self.server.close()

    def joined(self) -> str:
        return next((name for name, password in self.nets.items() if self.air.get(name) == password), "")

    async def net(self) -> int:
        """0 not set up, 1 no Wi-Fi, 2 on Wi-Fi but the computer isn't reached, 3 reaching the computer."""
        if not self.nets or not self.key:
            return 0
        if not self.joined():
            return 1
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as s:
                async with s.get(f"http://{self.ip}:{self.port}/ping", headers={"X-Stick-Key": self.key}) as r:
                    return 3 if r.status == 200 else 2
        except Exception:
            return 2

    async def _usb(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while line := await reader.readline():
                line = line.decode(errors="replace").strip("\r\n")
                if line == "SIM?":                        # the stand-in program writer asking (see write below)
                    if self.mode == "new" and self.hold_after is not None:
                        self._looked = self._looked or time.time()
                        if time.time() - self._looked >= self.hold_after:
                            self.mode = "loading"
                    writer.write(f"SIM {self.mode}\n".encode())
                elif line.startswith("SIM press "):       # a person pressing: SIM press <16 kHz wav> [dry] -> one JSON line
                    import wave
                    _, _, path, *dry = line.split(" ")
                    with wave.open(path) as w:
                        got = await self.press(w.readframes(w.getnframes()), dry=bool(dry))
                    got["sound"] = [len(b) for b in got.pop("sound")] if "keep" not in dry else [b.hex() for b in got.pop("sound")]
                    writer.write((json.dumps(got) + "\n").encode())
                elif line == "SIM written":
                    self.mode = "ken"
                    writer.write(b"SIM ok\n")
                elif self.mode == "ken":
                    writer.write((await self._command(line)).encode())
                elif line.strip():
                    writer.write(b">>> \r\n")             # another program's prompt: not an answer Ken understands
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    async def _command(self, line: str) -> str:
        line = line.strip()
        if not line:
            return ""
        self.lines.append(line)
        cmd, _, arg = line.partition(" ")
        if cmd == "wifi":
            name, _, password = arg.partition("\t")
            self.nets[name] = password
            return "OK wifi saved\n"
        if cmd == "key":
            self.key = arg
            return "OK key saved\n"
        if cmd == "host":
            self.host = arg
            return "OK\n"
        if cmd == "ip":
            self.ip = arg
            return "OK\n"
        if cmd == "port":
            self.port = int(arg)
            return "OK\n"
        if cmd == "status":
            net = await self.net()
            return "STATUS " + json.dumps({"fw": "ken-stick 0.4", "net": net, "wifi": self.joined(), "networks": len(self.nets),
                                           "key": bool(self.key), "host": self.host, "bridge": self.ip if net == 3 else ""}) + "\n"
        return "ERR unknown\n"

    async def press(self, pcm: bytes, dry: bool = False) -> dict:
        """Hold, talk, let go: the recording goes up whole, then the answer is followed in short steps."""
        self.seq += 1
        base, head = f"http://{self.ip}:{self.port}", {"X-Stick-Key": self.key}
        out = {"heard": "", "replies": [], "sound": [], "state": "", "error": ""}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
            async with s.post(f"{base}/talk?speak=1" + ("&dry=1" if dry else ""), data=pcm,
                              headers={**head, "X-Rate": "16000", "X-Take": f"sim-{self.seq}", "Content-Type": "application/octet-stream"}) as r:
                body = await r.json()
                if r.status != 200:
                    return {**out, "state": "refused", "error": body.get("error", "")}
            n = a = 0
            end = time.time() + 200
            while time.time() < end:
                async with s.get(f"{base}/poll?w=0.5&id={body['id']}&n={n}&a={a}", headers=head) as r:
                    p = await r.json()
                out["heard"] = p["heard"] or out["heard"]
                out["replies"] += p["replies"]
                n = p["n"]
                while a < p["segs"]:
                    async with s.get(f"{base}/audio?raw=1&id={body['id']}&seg={a}", headers=head) as r:
                        out["sound"].append(await r.read())
                    a += 1
                if p["state"] in ("done", "error") and a >= p["segs"]:
                    return {**out, "state": p["state"], "error": p["error"]}
        return {**out, "state": "gave up"}


def write(args: list[str]) -> int:
    """The stand-in for the tool that writes the stick's program: takes the same arguments, checks them the way the
    real one would trip over them, and asks the stand-in stick whether it is in its loading mode."""
    import socket
    from pathlib import Path
    port = args[args.index("--port") + 1]
    host, _, number = port.removeprefix("socket://").partition(":")
    files = [(args[i], args[i + 1]) for i in range(args.index("write-flash") + 1, len(args) - 1) if args[i].startswith("0x")]
    with socket.create_connection((host, int(number)), timeout=5) as c:
        f = c.makefile("rw")
        f.write("SIM?\n")
        f.flush()
        if f.readline().strip() != "SIM loading":
            print("A fatal error occurred: Failed to connect to ESP32-S3: No serial data received.")
            return 2
        for where, name in files:
            size = Path(name).stat().st_size
            for pct in (0, 25, 50, 75, 100):
                print(f"Writing at {where} [====] {pct:5.1f}% {size * pct // 100}/{size} bytes...", flush=True)
                time.sleep(0.15 if size > 100000 else 0)
            print("Hash of data verified.", flush=True)
        f.write("SIM written\n")
        f.flush()
        f.readline()
    print("Hard resetting with a watchdog...")
    return 0


async def main(argv: list[str]) -> None:
    opt = lambda k, d=None: argv[argv.index(k) + 1] if k in argv else d  # noqa: E731
    air = dict(x.split("=", 1) for x in (opt("--wifi", "Home=right-password")).split(","))
    joined = opt("--joined")
    sim = SimStick(opt("--mode", "new"), air, {joined: air[joined]} if joined else None)
    if opt("--hold-after"):
        sim.hold_after = float(opt("--hold-after"))
    print("stand-in stick at", await sim.start(int(opt("--port", "5599"))), "mode", sim.mode, flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--write"]:
        raise SystemExit(write(sys.argv[2:]))
    asyncio.run(main(sys.argv[1:]))
