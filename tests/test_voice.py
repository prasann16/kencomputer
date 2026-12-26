"""Shared Telegram/desktop transcription without network or model downloads."""
from types import SimpleNamespace
import pytest
import sys

import voice


def test_cached_model_reused_and_quiet_speech_preserved(monkeypatch):
    loads, calls = [], []

    class Model:
        def __init__(self, name, **kwargs):
            loads.append((name, kwargs))

        def transcribe(self, path, **kwargs):
            calls.append((path, kwargs))
            return iter([SimpleNamespace(text=' quiet speech ', start=0, end=2)]), SimpleNamespace(duration=3, language='en', language_probability=0.98)

    monkeypatch.setitem(sys.modules, 'faster_whisper', SimpleNamespace(WhisperModel=Model))
    monkeypatch.setattr(voice, '_model', None)
    monkeypatch.setenv('WHISPER_MODEL', 'small')
    voice.get_whisper()  # startup preload
    assert voice.transcribe('recording.webm') == 'quiet speech'
    assert voice.transcribe('attachment.m4a') == 'quiet speech'
    assert loads == [('small', dict(device='cpu', compute_type='int8', local_files_only=True))]
    opts = {'vad_filter': False, 'condition_on_previous_text': False, 'word_timestamps': False, 'beam_size': 1}
    assert calls == [('recording.webm', opts), ('attachment.m4a', opts)]


def test_download_only_when_cache_missing_and_honor_configuration(monkeypatch):
    loads = []

    def model(name, **kwargs):
        loads.append((name, kwargs))
        if kwargs.get('local_files_only'):
            raise FileNotFoundError('not installed')
        return object()

    monkeypatch.setitem(sys.modules, 'faster_whisper', SimpleNamespace(WhisperModel=model))
    monkeypatch.setattr(voice, '_model', None)
    monkeypatch.setenv('WHISPER_MODEL', 'base.en')
    voice.get_whisper()
    assert loads == [('base.en', dict(device='cpu', compute_type='int8', local_files_only=True)),
                     ('base.en', dict(device='cpu', compute_type='int8'))]


def test_an_unsure_language_guess_is_transcribed_as_english(monkeypatch):
    calls = []

    class Model:
        def transcribe(self, path, **kwargs):
            calls.append(kwargs.get('language'))
            if kwargs.get('language') == 'en':
                return iter([SimpleNamespace(text=' read the previous voice note ', start=0, end=3)]), SimpleNamespace(duration=4, language='en', language_probability=1.0)
            return iter([]), SimpleNamespace(duration=4, language='nn', language_probability=0.31)

    monkeypatch.setattr(voice, '_model', Model())
    assert voice.transcribe('note.oga') == 'read the previous voice note'
    assert calls == [None, 'en']


def test_a_confident_other_language_is_kept(monkeypatch):
    calls = []

    class Model:
        def transcribe(self, path, **kwargs):
            calls.append(kwargs.get('language'))
            return iter([SimpleNamespace(text=' olá ', start=0, end=1)]), SimpleNamespace(duration=1, language='pt', language_probability=0.93)

    monkeypatch.setattr(voice, '_model', Model())
    assert voice.transcribe('note.oga') == 'olá'
    assert calls == [None]



def test_someone_who_set_a_language_and_speaks_two_still_gets_both(monkeypatch):
    """KEN_VOICE_LANGUAGE has always meant "when unsure": setting it must not force every note into it."""
    calls = []

    class Model:
        def transcribe(self, path, **kwargs):
            calls.append(kwargs.get('language'))
            if path == 'english.oga':
                return iter([SimpleNamespace(text=' see you at nine ', start=0, end=2)]), SimpleNamespace(duration=2, language='en', language_probability=0.97)
            return iter([SimpleNamespace(text=' até logo ', start=0, end=1)]), SimpleNamespace(duration=1, language='pt', language_probability=0.95)

    monkeypatch.setattr(voice, '_model', Model())
    monkeypatch.setattr(voice, 'FALLBACK', 'pt')
    assert voice.transcribe('english.oga') == 'see you at nine'
    assert voice.transcribe('portuguese.oga') == 'até logo'
    assert calls == [None, None]  # guessed each time, never pinned


def test_the_language_guess_is_skipped_only_when_asked(monkeypatch):
    calls = []

    class Model:
        def transcribe(self, path, **kwargs):
            calls.append(kwargs.get('language'))
            return iter([SimpleNamespace(text=' olá ', start=0, end=1)]), SimpleNamespace(duration=1, language=kwargs['language'], language_probability=1.0)

    monkeypatch.setattr(voice, '_model', Model())
    monkeypatch.setattr(voice, 'FALLBACK', 'pt')
    monkeypatch.setenv('KEN_VOICE_DETECT', '0')
    assert voice.transcribe('note.oga') == 'olá'
    assert calls == ['pt']  # one pass, no guess


# ---------------------------------------------------------------- the Apple GPU model (MLX)
def gpu_mac(monkeypatch, tmp_path, memory_gb=16, installed=True, model=True):
    """This computer as an Apple Silicon Mac with mlx-whisper in the build and the MLX model on disk."""
    monkeypatch.setattr(voice.sys, 'platform', 'darwin')
    monkeypatch.setattr(voice.platform, 'machine', lambda: 'arm64')
    monkeypatch.setattr(voice, '_memory', lambda: memory_gb * 2**30)
    monkeypatch.setattr(voice.importlib.util, 'find_spec', lambda name: object() if installed else None)
    monkeypatch.setattr(voice, 'fast_folder', lambda: tmp_path / 'mlx-small' if model else None)
    monkeypatch.setattr(voice, '_on_mlx', lambda fn, *args: fn(*args))
    monkeypatch.setattr(voice, '_fast', None)
    monkeypatch.setattr(voice, '_fast_off', False)
    monkeypatch.setattr(voice, '_model', None)
    monkeypatch.setenv('KEN_HOME', str(tmp_path))
    monkeypatch.delenv('KEN_VOICE_MLX', raising=False)
    monkeypatch.delenv('WHISPER_MODEL', raising=False)


def cpu_model(said=' from the cpu '):
    class Model:
        calls = 0

        def transcribe(self, path, **kwargs):
            Model.calls += 1
            return iter([SimpleNamespace(text=said, start=0, end=1)]), SimpleNamespace(duration=1, language='en', language_probability=0.99)
    return Model


def test_the_gpu_model_is_only_for_apple_silicon_with_memory_and_can_be_switched_off(monkeypatch, tmp_path):
    gpu_mac(monkeypatch, tmp_path)
    assert voice.fast_wanted()
    monkeypatch.setenv('KEN_VOICE_MLX', '0')
    assert not voice.fast_wanted()  # the switch
    monkeypatch.delenv('KEN_VOICE_MLX')
    monkeypatch.setattr(voice.platform, 'machine', lambda: 'x86_64')
    assert not voice.fast_wanted()  # an Intel Mac
    gpu_mac(monkeypatch, tmp_path)
    monkeypatch.setattr(voice.sys, 'platform', 'linux')
    assert not voice.fast_wanted()
    gpu_mac(monkeypatch, tmp_path, memory_gb=8)
    assert not voice.fast_wanted()  # an 8 GB Mac keeps the smaller CPU model
    monkeypatch.setenv('KEN_VOICE_MLX', '1')
    assert voice.fast_wanted()  # unless asked
    gpu_mac(monkeypatch, tmp_path, installed=False)
    assert not voice.fast_wanted()  # a build without mlx-whisper
    gpu_mac(monkeypatch, tmp_path)
    monkeypatch.setenv('WHISPER_MODEL', 'base')
    assert not voice.fast_wanted()  # someone's own choice of model stays theirs


def test_the_gpu_model_transcribes_in_the_same_shape_with_word_timings(monkeypatch, tmp_path):
    gpu_mac(monkeypatch, tmp_path)
    loaded, asked = [], []
    monkeypatch.setattr(voice, '_load_fast', loaded.append)

    def fast(folder, path, words):
        asked.append((folder, path, words))
        NS = SimpleNamespace
        return [NS(start=0.0, end=1.2, text=' from the gpu', words=[NS(word=' from', start=0.0, end=0.3)] if words else [])], \
            NS(duration=1.5, language='en', language_probability=0.99)

    monkeypatch.setattr(voice, '_fast_segments', fast)
    cpu = cpu_model()
    monkeypatch.setitem(sys.modules, 'faster_whisper', SimpleNamespace(WhisperModel=cpu))
    assert voice.transcribe('note.oga') == 'from the gpu'
    assert voice.transcribe('second.oga') == 'from the gpu'
    assert loaded == [str(tmp_path / 'mlx-small')] and voice.ready()  # loaded once
    assert cpu.calls == 0 and voice._model is None  # the CPU model never loaded
    assert not (tmp_path / 'voice-mlx-trying').exists()
    video = tmp_path / 'clip.mp4'
    video.write_bytes(b'')
    voice.captions(str(video))
    assert asked[-1] == (str(tmp_path / 'mlx-small'), str(video), True)
    import json
    assert json.loads((tmp_path / 'clip.words.json').read_text()) == [{'w': 'from', 's': 0.0, 'e': 0.3}]


def test_a_gpu_model_that_fails_falls_back_to_the_cpu_model(monkeypatch, tmp_path):
    cpu = cpu_model()
    monkeypatch.setitem(sys.modules, 'faster_whisper', SimpleNamespace(WhisperModel=lambda name, **kw: cpu()))

    def broken(*args):
        raise RuntimeError('There is no Stream(gpu, 0) in current thread.')

    # It won't load (an import error, no GPU, a damaged download): this note and the next come from the CPU.
    gpu_mac(monkeypatch, tmp_path)
    monkeypatch.setattr(voice, '_load_fast', broken)
    assert voice.transcribe('note.oga') == 'from the cpu'
    assert voice._fast_off and not voice.fast_wanted()
    assert voice.transcribe('note.oga') == 'from the cpu'

    # It loaded, then fails on a note: the same note is transcribed by the CPU model, nothing is lost.
    gpu_mac(monkeypatch, tmp_path)
    monkeypatch.setattr(voice, '_load_fast', lambda folder: None)
    monkeypatch.setattr(voice, '_fast_segments', broken)
    assert voice.transcribe('note.oga') == 'from the cpu'
    assert voice._fast_off

    # Not downloaded yet: the CPU model, without trying.
    gpu_mac(monkeypatch, tmp_path, model=False)
    monkeypatch.setattr(voice, '_load_fast', broken)
    assert voice.transcribe('note.oga') == 'from the cpu'
    assert not voice._fast_off


def test_a_gpu_load_that_took_the_engine_down_twice_is_not_tried_again(monkeypatch, tmp_path):
    gpu_mac(monkeypatch, tmp_path)
    (tmp_path / 'voice-mlx-trying').write_text('2')  # two loads began and never finished
    assert not voice.fast_wanted()
    (tmp_path / 'voice-mlx-trying').write_text('1')  # once can be a restart at the wrong moment
    assert voice.fast_wanted()


def test_voice_keeps_working_on_the_old_model_while_the_gpu_one_downloads(monkeypatch, tmp_path):
    import threading
    gpu_mac(monkeypatch, tmp_path, model=False)
    cpu = cpu_model()
    monkeypatch.setitem(sys.modules, 'faster_whisper', SimpleNamespace(WhisperModel=lambda name, **kw: cpu()))
    monkeypatch.setattr(voice, '_cpu_folder', lambda: tmp_path)  # they already have today's model
    arrived, fetching = threading.Event(), threading.Event()

    def fetch():
        fetching.set()
        assert arrived.wait(5)
        monkeypatch.setattr(voice, 'fast_folder', lambda: tmp_path / 'mlx-small')

    monkeypatch.setattr(voice, '_fetch_fast', fetch)
    monkeypatch.setattr(voice, '_load_fast', lambda folder: None)
    monkeypatch.setattr(voice, '_fast_segments', lambda folder, path, words: (
        [SimpleNamespace(start=0, end=1, text=' from the gpu', words=[])], SimpleNamespace(duration=1, language='en', language_probability=1.0)))
    voice.load()
    assert fetching.wait(5)
    assert voice.ready() and voice.downloaded()
    assert voice.transcribe('note.oga') == 'from the cpu'  # mid-download: the model they had
    arrived.set()
    for t in threading.enumerate():
        if t.name == 'ken-voice-upgrade':
            t.join(5)
    assert voice.transcribe('note.oga') == 'from the gpu'
    assert voice._model is None  # and the old one no longer holds memory


def test_a_new_install_on_a_gpu_mac_downloads_one_model_and_shows_its_progress(monkeypatch, tmp_path):
    gpu_mac(monkeypatch, tmp_path, model=False)
    monkeypatch.setattr(voice, '_cpu_folder', lambda: tmp_path / 'hub' / 'models--Systran--faster-whisper-small')
    fetched = []

    def fetch():
        fetched.append(1)
        monkeypatch.setattr(voice, 'fast_folder', lambda: tmp_path / 'mlx-small')

    assert not voice.downloaded()
    assert voice.model_folder() == (tmp_path / 'hub' / 'models--mlx-community--whisper-small-mlx', 481)
    monkeypatch.setattr(voice, '_fetch_fast', fetch)
    monkeypatch.setattr(voice, '_load_fast', lambda folder: None)
    monkeypatch.setitem(sys.modules, 'faster_whisper', SimpleNamespace(WhisperModel=lambda *a, **k: pytest.fail('downloaded both')))
    voice.load()
    assert fetched == [1] and voice.ready() and voice.downloaded()
    # Off the GPU path (Intel, Linux, the switch), the first-run notes still follow faster-whisper's folder.
    monkeypatch.setenv('KEN_VOICE_MLX', '0')
    assert voice.model_folder() == (tmp_path / 'hub' / 'models--Systran--faster-whisper-small', 484)


def test_the_gpu_segments_keep_the_unsure_language_rule(monkeypatch, tmp_path):
    """mlx-whisper, faked: a confident Portuguese note stays Portuguese, an unsure guess becomes English."""
    import numpy as np
    asked = []
    guess = {}
    NS = SimpleNamespace

    def transcribe(audio, **kw):
        asked.append(kw)
        return {'segments': [{'start': np.float64(0.0), 'end': np.float64(1.0), 'text': ' olá',
                              'words': [{'word': ' olá', 'start': np.float64(0.0), 'end': np.float64(0.5), 'probability': 0.9}]}]}

    model = NS(dims=NS(n_mels=80), detect_language=lambda mel: (None, dict(guess)))
    mel = NS(astype=lambda dtype: 'mel')
    core = NS(float16='f16')
    fakes = {
        'mlx': NS(core=core), 'mlx.core': core, 'mlx_whisper': NS(transcribe=transcribe),
        'mlx_whisper.audio': NS(N_FRAMES=3000, N_SAMPLES=480000, SAMPLE_RATE=16000,
                                log_mel_spectrogram=lambda audio, **kw: 'mel', pad_or_trim=lambda m, n, axis: mel),
        'mlx_whisper.transcribe': NS(ModelHolder=NS(get_model=lambda folder, dtype: model)),
        'faster_whisper': NS(), 'faster_whisper.audio': NS(decode_audio=lambda path, sampling_rate: np.zeros(32000, dtype=np.float32)),
    }
    for name, module in fakes.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delenv('KEN_VOICE_DETECT', raising=False)
    guess.update(pt=0.93, en=0.05)
    segments, info = voice._fast_segments('folder', 'note.oga', True)
    assert asked[-1]['language'] == 'pt' and asked[-1]['word_timestamps'] is True and asked[-1]['condition_on_previous_text'] is False
    assert (info.language, info.duration) == ('pt', 2.0) and info.language_probability == 0.93
    assert [(s.start, s.end, s.text) for s in segments] == [(0.0, 1.0, ' olá')]
    word = segments[0].words[0]
    assert (word.word, word.start, word.end) == (' olá', 0.0, 0.5) and type(word.start) is float
    guess.clear()
    guess.update(nn=0.31, en=0.2)
    _, info = voice._fast_segments('folder', 'note.oga', False)
    assert asked[-1]['language'] == 'en' and info.language == 'en'


def test_captions_write_subtitles_next_to_the_file(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS

    import voice

    video = tmp_path / "podcast.mp4"
    video.write_bytes(b"")
    segs = [NS(start=0.0, end=3.58, text=" This week we chased every late invoice.", words=[NS(word=" This", start=0.0, end=0.31)]),
            NS(start=3725.5, end=3727.0, text=" Bye.", words=[NS(word=" Bye.", start=3725.5, end=3726.004)])]
    monkeypatch.setattr(voice, "_segments", lambda path, words=False: (segs, NS(duration=3727.0)))
    out = voice.captions(str(video))
    assert (tmp_path / "podcast.srt").read_text().startswith("1\n00:00:00,000 --> 00:00:03,580\nThis week we chased every late invoice.\n")
    assert "01:02:05,500 --> 01:02:07,000" in (tmp_path / "podcast.srt").read_text()
    assert "62.1 minutes" in out and "[01:02:05–01:02:07] Bye." in out
    import json
    assert json.loads((tmp_path / "podcast.words.json").read_text()) == [{"w": "This", "s": 0.0, "e": 0.31}, {"w": "Bye.", "s": 3725.5, "e": 3726.0}]
    with pytest.raises(ValueError, match="No file"):
        voice.captions(str(tmp_path / "missing.mp4"))


def test_caption_words_split_by_whisper_join_back(tmp_path, monkeypatch):
    """ "24-7", "follow-up", "kencomputer.dev": Whisper hands back pieces, and captions showed "24 -7"."""
    import json
    from types import SimpleNamespace as NS

    import voice

    video = tmp_path / "launch.mp4"
    video.write_bytes(b"")
    said = [(" on", 0.0, 0.2), (" 24", 0.2, 0.5), ("-7.", 0.5, 0.9), (" follow", 1.0, 1.3), ("-up", 1.3, 1.5),
            (" go", 2.0, 2.2), (" to", 2.2, 2.3), (" kencomputer", 2.3, 2.9), (".dev", 2.9, 3.3), (" it", 3.4, 3.5), ("'s", 3.5, 3.6),
            (" 50", 3.7, 3.9), ("%", 3.9, 4.0), (" off.", 4.0, 4.3)]
    segs = [NS(start=0.0, end=4.3, text="".join(w for w, _, _ in said), words=[NS(word=w, start=s, end=e) for w, s, e in said]),
            NS(start=5.0, end=6.0, text=" ...and then.", words=[NS(word="...and", start=5.0, end=5.4), NS(word=" then.", start=5.4, end=6.0)])]
    monkeypatch.setattr(voice, "_segments", lambda path, words=False: (segs, NS(duration=6.0)))
    voice.captions(str(video))
    words = json.loads((tmp_path / "launch.words.json").read_text())
    assert [w["w"] for w in words] == ["on", "24-7.", "follow-up", "go", "to", "kencomputer.dev", "it's", "50%", "off.", "...and", "then."]
    assert words[1] == {"w": "24-7.", "s": 0.2, "e": 0.9}
