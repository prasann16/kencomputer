"""Shared local speech transcription for Telegram and desktop."""
import importlib.util
import json
import logging
import os
import platform
import sys
import threading
import time
from pathlib import Path

import crash

log = logging.getLogger("ken.voice")
_model = None
_lock = threading.RLock()
SURE = 0.6  # below this the language guess is noise
FALLBACK = os.environ.get("KEN_VOICE_LANGUAGE", "en")
# One guess at a time, not five side by side: about a third faster on a long note for 0.4 points of accuracy.
BEAM = 1
# The same Whisper small, as Apple GPU (MLX) weights: about 4x faster than the CPU on an Apple Silicon Mac.
MLX_REPO = "mlx-community/whisper-small-mlx"
MLX_MB = 481
MLX_FILES = ["config.json", "weights.npz"]
MLX_MIN_MEMORY = 15 * 2**30  # it holds about 1 GB more than the CPU model: Macs with 16 GB and up
MLX_CACHE = 256 * 2**20  # MLX keeps freed GPU memory to reuse; unbounded, that grew past 2 GB
_fast = None  # the MLX model's folder, once it's loaded
_fast_off = False  # it failed here: the CPU model for the rest of this run
_pool = None


def pinned() -> str | None:
    """KEN_VOICE_DETECT=0 skips the language guess (a third of a short note's time on the CPU): every note is taken
    as KEN_VOICE_LANGUAGE, English unless set. Only for someone who speaks one language to Ken; the guess stays on
    otherwise, since KEN_VOICE_LANGUAGE alone has always meant "when unsure", and people who set it mix languages."""
    return FALLBACK if os.environ.get("KEN_VOICE_DETECT") == "0" else None


def _cpu_folder() -> Path:
    from huggingface_hub.constants import HF_HUB_CACHE
    return Path(HF_HUB_CACHE) / f"models--Systran--faster-whisper-{os.environ.get('WHISPER_MODEL', 'small')}"


def fast_wanted() -> bool:
    """The Apple GPU model: Apple Silicon, enough memory, the default model, mlx-whisper in this build.
    KEN_VOICE_MLX=0 turns it off, =1 skips the memory check."""
    switch = os.environ.get("KEN_VOICE_MLX", "")
    if switch == "0" or _fast_off or sys.platform != "darwin" or platform.machine() != "arm64":
        return False
    if os.environ.get("WHISPER_MODEL", "small") != "small" or importlib.util.find_spec("mlx_whisper") is None:
        return False
    return switch == "1" or (_memory() >= MLX_MIN_MEMORY and _tries() < 2)


def _memory() -> int:
    return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")


def _trying() -> Path:
    # Counts loads that never finished. A GPU fault ends the whole engine, with nothing to catch, so the
    # only way to fall back from one is to see, after the restart, that the last tries didn't come back.
    return Path(os.environ.get("KEN_HOME") or Path.home() / ".ken") / "voice-mlx-trying"


def _tries() -> int:
    try:
        return int(_trying().read_text())
    except (OSError, ValueError):
        return 0


def fast_folder() -> Path | None:
    """The MLX model on this computer, whole, or None."""
    try:
        from huggingface_hub import snapshot_download
        folder = Path(snapshot_download(MLX_REPO, allow_patterns=MLX_FILES, local_files_only=True))
    except Exception:
        return None
    return folder if all((folder / name).is_file() for name in MLX_FILES) else None


def _fetch_fast() -> None:
    from huggingface_hub import snapshot_download
    snapshot_download(MLX_REPO, allow_patterns=MLX_FILES)


def _on_mlx(fn, *args):
    """MLX arrays can only be used on the thread that made them ("There is no Stream(gpu, 0) in current thread"),
    and voice notes arrive on whichever thread is free: one thread does all of it."""
    global _pool
    if _pool is None:
        from concurrent.futures import ThreadPoolExecutor
        _pool = ThreadPoolExecutor(1, thread_name_prefix="ken-voice-mlx")
    return _pool.submit(fn, *args).result()


def _load_fast(folder: str) -> None:
    import mlx.core as mx
    import numpy as np
    import mlx_whisper
    from mlx_whisper.transcribe import ModelHolder
    mx.set_cache_limit(MLX_CACHE)
    ModelHolder.get_model(folder, mx.float16)
    # A second of silence: the GPU's first run is the slow one, and a Mac that can't run it says so now.
    mlx_whisper.transcribe(np.zeros(16000, dtype=np.float32), path_or_hf_repo=folder, language="en", verbose=None)


def get_fast() -> str | None:
    """The MLX model, loaded, or None: use the CPU model (not this Mac, not downloaded yet, or it failed)."""
    global _fast, _fast_off
    with _lock:
        if not fast_wanted():
            return None
        if _fast is None:
            folder = fast_folder()
            if folder is None:
                return None
            log.info("loading whisper model %s on the Apple GPU ...", MLX_REPO)
            marker = _trying()
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(str(_tries() + 1))
                _on_mlx(_load_fast, str(folder))
                _fast = str(folder)
            except Exception:
                log.exception("the Apple GPU voice model didn't load; using the CPU model")
                _fast_off = True
                return None
            finally:
                marker.unlink(missing_ok=True)  # still here to say so: only a load that ended the engine leaves it
        return _fast


def _upgrade() -> None:
    """Voice already works on the CPU model: fetch the faster one behind it and switch when it's whole."""
    global _model
    try:
        _fetch_fast()
        if get_fast():
            with _lock:
                _model = None  # two models would hold twice the memory
            log.info("voice notes now use the Apple GPU model")
    except Exception as exc:
        log.warning("couldn't fetch the faster voice model (%s); trying again at the next start", exc)


def load() -> None:
    """Get voice ready at start: the Apple GPU model where it fits, else the CPU model as before."""
    with _lock:  # a voice note that arrives meanwhile waits for this, as it always has for the first download
        if fast_wanted() and fast_folder() is None:
            if _cpu_folder().exists():
                get_whisper()
                threading.Thread(target=_upgrade, name="ken-voice-upgrade", daemon=True).start()
                return
            try:
                _fetch_fast()  # a new install downloads one model, not both
            except Exception as exc:
                log.warning("couldn't fetch the faster voice model (%s); using the CPU model", exc)
        if get_fast() is None:
            get_whisper()


def model_folder() -> tuple[Path, int | None]:
    """Where the model this Ken will use is (or is arriving), and its size in MB if known: for the first-run notes."""
    if fast_wanted() and (fast_folder() or not _cpu_folder().exists()):
        return _cpu_folder().parent / ("models--" + MLX_REPO.replace("/", "--")), MLX_MB
    from onboarding import WHISPER_MB
    return _cpu_folder(), WHISPER_MB.get(os.environ.get("WHISPER_MODEL", "small"))


def downloaded() -> bool:
    """A model is on this computer, so a voice note won't wait for a download."""
    return _cpu_folder().exists() or (fast_wanted() and fast_folder() is not None)


def get_whisper():
    global _model
    with _lock:
        if _model is None:
            from faster_whisper import WhisperModel
            name = os.environ.get("WHISPER_MODEL", "small")
            log.info("loading whisper model %s ...", name)
            # Reuse the installed model without a network revision check.
            try:
                _model = WhisperModel(name, device="cpu", compute_type="int8", local_files_only=True)
            except FileNotFoundError:
                _model = WhisperModel(name, device="cpu", compute_type="int8")
        return _model


def ready() -> bool:
    return _model is not None or _fast is not None


# ---------------------------------------------------------------- in the cloud
# A Ken on a computer in the cloud has no local model (it needs ~1.5 GB of memory). There, the host transcribes:
# Ken sends the audio to KEN_TRANSCRIBE_URL (by default the host's /box/transcribe, next to its Ken AI credits),
# which runs Whisper and answers with Whisper's own segments and word timings. Same results, no model here.
CHUNK_SECONDS = 600  # long recordings go up in 10-minute parts


def cloud_url() -> str:
    url = os.environ.get("KEN_TRANSCRIBE_URL", "").strip()
    if not url:
        ai = os.environ.get("KEN_INCLUDED_AI_URL", "").strip().rstrip("/")
        if ai.startswith("https://") and ai.endswith("/ai"):
            url = ai[: -len("/ai")] + "/box/transcribe"
    return url if url.startswith("https://") else ""


def cloud_token() -> str:
    return (os.environ.get("KEN_TRANSCRIBE_TOKEN") or os.environ.get("KEN_INCLUDED_AI_TOKEN") or "").strip()


def cloud() -> bool:
    """Transcribe through the host: the host offers it, and there's no local model."""
    if not (cloud_url() and cloud_token()):
        return False  # most Kens (a Mac, a server): no host, decided without looking for a model
    from onboarding import voice_installed
    try:
        return not voice_installed()
    except (ImportError, ValueError):
        return True


def _post_audio(path: Path, language: str | None) -> dict:
    import urllib.error
    import urllib.request
    url = cloud_url() + (f"?language={language}" if language else "")
    request = urllib.request.Request(url, data=path.read_bytes(), method="POST", headers={
        # A named client: Cloudflare in front of the host refuses Python's default "Python-urllib" (403).
        "authorization": f"Bearer {cloud_token()}", "content-type": "audio/mpeg", "user-agent": "Ken"})
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read()).get("error", "")
        except Exception:
            pass
        log.warning("cloud transcription refused: %s %s", exc.code, detail)
        raise RuntimeError(detail or "Transcription isn't available right now. Try again in a minute.") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        log.warning("cloud transcription unreachable: %s", exc)
        raise RuntimeError("Couldn't reach the transcription service. Try again in a minute.") from None


def _cloud_segments(path: str):
    import shutil
    import subprocess
    import tempfile
    from types import SimpleNamespace as NS

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg isn't installed on this computer.")
    with tempfile.TemporaryDirectory(prefix="ken-voice-") as tmp:
        # Mono 16 kHz MP3 in 10-minute parts: small to send, all Whisper needs.
        cmd = [ffmpeg, "-v", "error", "-y", "-i", path, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "48k",
               "-f", "segment", "-segment_time", str(CHUNK_SECONDS), "-reset_timestamps", "1", str(Path(tmp) / "part%03d.mp3")]
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        parts = sorted(Path(tmp).glob("part*.mp3"))
        if done.returncode != 0 or not parts:
            raise RuntimeError("Couldn't read the audio in this file.")
        segments, offset, language, probability = [], 0.0, "", 1.0
        for part in parts:
            out = _post_audio(part, None)
            info = out.get("transcription_info") or {}
            if info.get("language") not in (None, "", "en") and (info.get("language_probability") or 0) < SURE:
                log.info("unsure language guess %s; transcribing as %s", info.get("language"), FALLBACK)
                out = _post_audio(part, FALLBACK)
                info = out.get("transcription_info") or {}
            language = language or info.get("language", "")
            probability = min(probability, info.get("language_probability") or 1.0)
            for s in out.get("segments") or []:
                words = [NS(word=w.get("word", ""), start=offset + float(w.get("start", 0)), end=offset + float(w.get("end", 0)))
                         for w in s.get("words") or []]
                segments.append(NS(start=offset + float(s.get("start", 0)), end=offset + float(s.get("end", 0)),
                                   text=s.get("text", ""), words=words))
            offset += float(info.get("duration") or CHUNK_SECONDS)
        return segments, NS(duration=offset, language=language, language_probability=probability)


def _fast_segments(folder: str, path: str, words: bool):
    """Whisper on the Apple GPU, handing back what faster-whisper does: segments (with words) and the info."""
    from types import SimpleNamespace as NS

    import mlx.core as mx
    import mlx_whisper
    from faster_whisper.audio import decode_audio  # the same decoder (PyAV) as the CPU path: no ffmpeg needed
    from mlx_whisper.audio import N_FRAMES, N_SAMPLES, SAMPLE_RATE, log_mel_spectrogram, pad_or_trim
    from mlx_whisper.transcribe import ModelHolder

    audio = decode_audio(path, sampling_rate=SAMPLE_RATE)
    language, probability = pinned(), 1.0
    if not language:
        # mlx-whisper guesses the language itself but keeps how sure it was to itself, and the unsure rule needs it.
        model = ModelHolder.get_model(folder, mx.float16)
        mel = pad_or_trim(log_mel_spectrogram(audio[:N_SAMPLES], n_mels=model.dims.n_mels, padding=N_SAMPLES), N_FRAMES, axis=-2)
        _, probs = model.detect_language(mel.astype(mx.float16))
        language = max(probs, key=probs.get)
        probability = float(probs[language])
        if language != "en" and probability < SURE:
            log.info("unsure language guess %s (%.2f); transcribing as %s", language, probability, FALLBACK)
            language = FALLBACK
    out = mlx_whisper.transcribe(audio, path_or_hf_repo=folder, language=language, condition_on_previous_text=False,
                                 word_timestamps=words, verbose=None)
    segments = [NS(start=float(s["start"]), end=float(s["end"]), text=s["text"],
                   words=[NS(word=w["word"], start=float(w["start"]), end=float(w["end"])) for w in s.get("words") or []])
                for s in out["segments"]]
    return segments, NS(duration=len(audio) / SAMPLE_RATE, language=language, language_probability=probability)


def _segments(path: str, words: bool = False):
    global _fast_off
    if cloud():
        return _cloud_segments(path)
    fast = get_fast()
    if fast:
        try:
            return _on_mlx(_fast_segments, fast, path, words)
        except Exception:
            log.exception("the Apple GPU voice model failed on %s; using the CPU model", Path(path).name)
            _fast_off = True
    # Keep Telegram's no-VAD behavior: filtering discarded quiet speech.
    model = get_whisper()
    opts = dict(vad_filter=False, condition_on_previous_text=False, word_timestamps=words, beam_size=BEAM)
    if pinned():
        segments, info = model.transcribe(path, language=pinned(), **opts)
        return list(segments), info
    # Segments decode lazily, so the language guess is free to check before any real work.
    segments, info = model.transcribe(path, **opts)
    if info.language != "en" and info.language_probability < SURE:
        # A short or accented note can read as Norwegian at 31%; decoding as that came back
        # empty after 78s. An unsure guess means English (or KEN_VOICE_LANGUAGE).
        log.info("unsure language guess %s (%.2f); transcribing as %s", info.language, info.language_probability, FALLBACK)
        segments, info = model.transcribe(path, language=FALLBACK, **opts)
    return list(segments), info


def transcribe(path: str) -> str:
    with _lock:
        started = time.monotonic()
        segments, info = _segments(path)
        text = " ".join(s.text.strip() for s in segments).strip()
        crash.track("voice_note", audio_seconds=round(info.duration, 1), took_seconds=round(time.monotonic() - started, 1),
                    empty=not text, language=getattr(info, "language", ""), gpu=_fast is not None and not _fast_off)
        log.info("transcribed %.1fs audio in %.2fs -> %d segments, %.1fs speech, %d chars",
                 info.duration, time.monotonic() - started, len(segments), sum(s.end - s.start for s in segments), len(text))
        return text


async def warmup():
    import asyncio
    try:
        await asyncio.to_thread(load)
    except Exception:
        log.exception("Voice preload failed; the next voice note will retry")


def _stamp(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def captions(path: str) -> str:
    """A timed transcript of a video or audio file, with subtitles (.srt) and every word's timing
    (.words.json, [{"w", "s", "e"}] in seconds, for word-by-word captions) saved next to it."""
    src = Path(path).expanduser()
    if not src.is_file():
        raise ValueError(f"No file at {src}.")
    with _lock:
        started = time.monotonic()
        segments, info = _segments(str(src), words=True)
    crash.track("captions", audio_seconds=round(info.duration), took_seconds=round(time.monotonic() - started))
    srt = src.with_suffix(".srt")
    srt.write_text("\n".join(f"{i}\n{_stamp(s.start)} --> {_stamp(s.end)}\n{s.text.strip()}\n" for i, s in enumerate(segments, 1)))
    timed = []
    for s in segments:
        for n, w in enumerate(s.words or []):
            text = w.word.strip()
            if not text:
                continue
            # Whisper splits "24-7", "follow-up", "kencomputer.dev", "it's" and "50%" into pieces; a piece that starts
            # with one of these belongs to the word before, or captions show "24 -7" and "kencomputer .dev".
            if n and timed and text[0] in "-.'’%" and (len(text) > 1 or text == "%") and not text.startswith(".."):
                timed[-1].update(w=timed[-1]["w"] + text, e=round(w.end, 2))
                continue
            timed.append({"w": text, "s": round(w.start, 2), "e": round(w.end, 2)})
    words = src.with_suffix(".words.json")
    words.write_text(json.dumps(timed))
    lines = "\n".join(f"[{_stamp(s.start)[:8]}–{_stamp(s.end)[:8]}] {s.text.strip()}" for s in segments)
    return f"{src.name}: {info.duration / 60:.1f} minutes. Subtitles saved to {srt}, each word's timing to {words}.\n\n{lines}"[:80000]
