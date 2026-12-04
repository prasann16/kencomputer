# Captions and subtitles

Two engines. Pick by the language, not by habit.

- **Free, on this computer: `transcribe_media`.** Good for clear English (and most single-language speech). It
  writes the transcript, `source.words.json` and subtitles. Use it first when there's no ElevenLabs key.
- **ElevenLabs Scribe** (about $0.20 an hour of audio, so a reel costs under a cent): better for Hindi and other
  Indian languages, Hinglish, accents, several speakers and noisy audio.

      <ken> --eleven captions --in videos/x/reel.mp4 --out videos/x/reel.srt [--lang hi] [--speakers]

  It writes `reel.srt` (short lines for vertical video, a new line at each sentence) and `reel.words.json`
  (every word with its time). `--max-chars 42` for wider landscape lines. Files up to 5 GB, 15 hours.

## What they get

- **"Add captions" on a reel:** animated word-by-word captions in Remotion (`graphics.md`). Give it the words (fix names and
  brand names first). This is the default for Reels/Shorts.
- **An SRT to upload** (YouTube, LinkedIn, X): send the `.srt`. Uploaded captions stay searchable and can be
  switched off by viewers.
- **Captions on the video itself** are Remotion (`graphics.md`) for a reel. Give it the words from
  `--eleven captions` or `transcribe_media`.
- **A long video with captions** (over about 2 minutes: the full talk, "the whole video with captions"): cut it as
  usual (`--video-cut <folder> all` for all of it), then `<ken> --video-captions <folder>`. It burns the same captions
  (their words, size, place, colours, emphasis) into `captioned.mp4` with ffmpeg in a few minutes, where Remotion
  would take most of an hour. Each word still appears as it's said, without the reel's little rise; only Inter,
  Montserrat and Instrument Serif. No graphics: anything else drawn on it is `--video-render`. Never burn an SRT in
  with your own ffmpeg command.
- **The full video with captions and a reel from it**: two folders (`videos/<name>-full/` and `videos/<name>/`), each
  with its own copy of `source.*` and its words, because each cut replaces its folder's `cut.mp4` and `props.json`.
- **Another language's subtitles:** translate the SRT yourself line by line, keeping every timestamp, or take the
  `.srt` a dub writes.

## Hinglish

Most Hinglish creators want Roman script ("kya scene hai"), not Devanagari. Ask once which they want and save it
in their video style note. Scribe may write Hindi words in Devanagari: transliterate those lines to Roman yourself,
keeping English words as they are. Read every line against the audio before sending; names and slang are where
both engines go wrong.
