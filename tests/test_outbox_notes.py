import asyncio

import bot
from test_outbox import FakeBot


def flush(monkeypatch, tmp_path, files):
    outbox = tmp_path / "outbox"
    outbox.mkdir()
    for name, content in files.items():
        (outbox / name).write_bytes(content if isinstance(content, bytes) else content.encode())
    monkeypatch.setattr(bot, "OUTBOX_DIR", outbox)
    monkeypatch.setattr(bot, "log_history", lambda *a, **k: None)
    fake = FakeBot()
    asyncio.run(bot.flush_outbox(fake, 1))
    return fake.sent, outbox


def test_a_short_report_is_read_as_a_message_not_a_file(monkeypatch, tmp_path):
    sent, outbox = flush(monkeypatch, tmp_path, {"report.md": "# Parts list\n\n- **Battery**: 400 mAh\n- Mic"})
    assert len(sent) == 1 and sent[0][0] == "text"
    text = sent[0][1]
    assert "report.md" in text and "<b>Parts list</b>" in text and "<b>Battery</b>: 400 mAh" in text
    assert not (outbox / "report.md").exists()


def test_a_note_s_table_and_paths_are_made_readable_like_a_reply(monkeypatch, tmp_path):
    note = "| Part | Price |\n|---|---|\n| Mic | 3 EUR |\n\nSaved in /Users/someone/.ken/work/parts.md"
    sent, _ = flush(monkeypatch, tmp_path, {"parts.txt": note})
    text = sent[0][1]
    assert "|" not in text and "Mic: 3 EUR" in text and "/Users/" not in text


def test_a_long_note_or_another_kind_still_goes_as_a_file(monkeypatch, tmp_path):
    sent, _ = flush(monkeypatch, tmp_path, {"long.md": "word " * 1000, "data.csv": "a,b\n1,2", "bad.md": b"\xff\xfe\x00"})
    assert sorted(sent) == [("file", "bad.md"), ("file", "data.csv"), ("file", "long.md")]
