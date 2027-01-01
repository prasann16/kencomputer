"""Load every native part Ken depends on and decode a short recording the way a voice
note is decoded. Runs on a plain Python and inside the bundled engine (`ken-engine -c`)."""
import importlib.util
import ssl

import aiohttp  # noqa: F401
import av
import claude_agent_sdk  # noqa: F401
import openai_codex  # noqa: F401
import cryptography.hazmat.bindings._rust  # noqa: F401
import ctranslate2  # noqa: F401
import icalendar  # noqa: F401
import recurring_ical_events  # noqa: F401
from faster_whisper.audio import decode_audio

wav = "desktop/checks/voice.wav"  # run from the repo root
samples = len(decode_audio(wav))
assert samples == 1600, samples
print(f"parts load: {ssl.OPENSSL_VERSION}, av {av.__version__}; voice decodes")

# Voice notes on the Apple GPU (desktop/gpu-voice.txt): only in the Apple Silicon app. A part of it missing from the
# bundle wouldn't break voice, Ken would quietly use the slower CPU model, so the release has to say so here.
if importlib.util.find_spec("mlx_whisper"):
    import mlx.core  # noqa: F401
    import mlx_whisper  # noqa: F401
    from mlx_whisper.tokenizer import get_tokenizer

    assert get_tokenizer(True).encode(" hello"), "mlx-whisper's vocabulary files"
    print("gpu voice parts load")

# A chat's commands go through Ken's own program in the app (`--held`, held.py). When that started a second Ken instead,
# every command in a chat hung (0.1.39-beta.3); only the bundled engine can show it, so the release checks it here.
import sys  # noqa: E402

if getattr(sys, "frozen", False) and sys.platform != "win32":
    import base64
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run([sys.executable, "--held", tmp + "/held", "home", "10", base64.b64encode(b"echo hi; exit 3").decode()],
                           capture_output=True, text=True, timeout=60, env={"PATH": "/usr/bin:/bin", "HOME": tmp, "KEN_HOME": tmp + "/ken"})
    assert (r.returncode, r.stdout) == (3, "hi\n"), (r.returncode, r.stdout, r.stderr[-400:])
    print("a chat's command runs through the app's own program")

# The Ken stick: its program is in the app, and the tool that writes it over USB runs inside the app's own program.
sys.path.insert(0, ".")  # run from the repo root; inside the app the modules are already there
import stick  # noqa: E402
import stick_setup  # noqa: E402
import serial.tools.list_ports  # noqa: E402, F401

program = stick.PROGRAM / "firmware.bin"
assert program.read_bytes()[0] == 0xE9, "the stick's program"
if getattr(sys, "frozen", False) and sys.platform != "win32":
    r = subprocess.run([*stick_setup.writer(), "image-info", str(program)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "ESP32-S3" in r.stdout, (r.returncode, r.stdout[-400:], r.stderr[-400:])
    # Its helper for the stick's chip is a data file: a write would fail at the stick without it.
    from esptool.targets import ESP32S3ROM  # noqa: E402
    from esptool.loader import StubFlasher  # noqa: E402
    assert StubFlasher(ESP32S3ROM).text, "the writer's helper for the stick's chip"
    print("the stick's program is here and its writer runs")
