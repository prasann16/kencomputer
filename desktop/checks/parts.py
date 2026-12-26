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
