---
name: clips
description: Pull the best 3 to 5 short reels out of a long video (a podcast, talk, stream, class, webinar, long YouTube video), from a file they send or a link (YouTube, Drive, Dropbox, a podcast page). Finds the strongest self-contained moments, scores them, waits for their picks, then cuts each into a vertical 1080x1920 reel with word-by-word captions. Use when they send a long video (over about 3 minutes) or a link to one, ask for clips, shorts or reels "out of this", or want the best moments of a long video. A long video or link with no request gets one line offering this.
---

# Long video → reels

A long video has a few moments that would work on their own as a reel. Find them, show them the shortlist, and turn
the ones they pick into finished reels. Each reel is edited with the `video` skill's kit (its `talking.md`,
`graphics.md`, `hooks.md`): this skill only finds the moments. `<ken>` below is the exact command in your
instructions. Only their own videos, or ones they have the rights to: someone else's podcast is a copyright claim,
so say that in one line and stop.

## When they didn't ask

A video over about 3 minutes, or a link to one, sent with no request: take a quick look (its length, what it is,
the opening words), then one line: "That's a 42-minute podcast on hiring. Want me to pull 3 to 5 reels out of it?"
Nothing else until they say yes.

## 1. Get the video (in the chat)

Make `videos/<short-name>/` in your workspace. Never change their original.

- **A file they sent**: copy it in as `source.<ext>`.
- **A link**: `yt-dlp` if this computer has it (`yt-dlp --version`):

      yt-dlp -f "bv*[height<=1080]+ba/b[height<=1080]" --merge-output-format mp4 -o "videos/<short-name>/source.%(ext)s" "<link>"

  A Google Drive or Dropbox link to the file works the same way. A private or login-only video (Zoom, Loom with a
  password, a course site): ask them to send the file or a share link. No `yt-dlp`: say in one line that you're
  adding the video downloader, install it with the computer's package manager (or `python3 -m pip install --user
  yt-dlp`), then go on. If that fails, ask them to send the file itself, once.
- `ffprobe` its length and size. Tell them in one line what it is and how long.

## 2. Find the moments (a background job)

Transcribing and reading a long video takes minutes, so this is one background job: the folder, the link or file,
and "find the moments, write `shortlist.md`, report it back, cut nothing".

1. `transcribe_media` on `source.<ext>` (free, on this computer; it leaves `source.words.json` with every word's
   timing). Read the whole transcript.
2. A contact sheet or two of the footage (`ffmpeg -v error -y -i source.<ext> -vf "fps=1/30,scale=270:-1,tile=6x6"
   -frames:v 1 checks/source.jpg`): how many people, where the speaker sits in the frame, any screen or slides.
3. Pick the **3 to 5** strongest moments. Each one must:
   - **Hook in the first 3 seconds**: it opens on a line that says something (a number, a result, a strong take, a
     mistake, a question the viewer has; see `hooks.md` in the `video` skill), never "so, um, going back to".
   - **Say one idea**, complete on its own: no "like I said earlier", no "he" with no name, no answer without its
     question.
   - **Run 20 to 60 seconds** once the waste is out.
   - **End clean**: on the payoff or a full stop, never mid-sentence or on "and".
4. Score each 1 to 10 (hook strength, stands alone, payoff) and drop anything under 6. Fewer good ones beat five
   weak ones.
5. Write `shortlist.md`, best first, one block each:

       1. "The first line, quoted" (12:04–12:51, ~45 s) 8/10
          Why: one short reason (a surprising number in the first line, ends on the answer).
          Hook text: 3 to 7 words on screen.

   The job's report is the shortlist, in a few short lines per clip.

## 3. Show the shortlist and wait (in the chat)

Send the shortlist as it is in `shortlist.md`: the first line quoted, the time, the length, the score and the reason.
Ask which ones to make. **Then stop and wait.** "All of them", "the top 3", or "1 and 4" are all picks. Only words
that say to skip this skip it ("just make them", "pick for me"), in this message or in your memory.

## 4. Make the reels (one background job, one at a time)

One background job for all the picked clips, made **one after another, never in parallel**: each render opens
Chrome and uses about a gigabyte, and two at once can run a laptop out of memory. For each pick, numbered by its
place in the shortlist:

1. Cut the stretch, with a second of room either side, frame exact (a `-c copy` cut drifts off the words):

       ffmpeg -v error -y -ss <start-1> -to <end+1> -i videos/<short-name>/source.<ext> -c:v libx264 -crf 18 -c:a aac videos/<short-name>-<n>/source.mp4

2. `transcribe_media` on that clip (seconds for a short clip): its own `source.words.json`, timed to the clip.
3. Edit it as a talking video with the `video` skill (`talking.md`, then `graphics.md`): `<ken> --video-cut
   videos/<short-name>-<n>`, keep the ranges from its first strong line to its payoff, and `--x` where the speaker
   sits when the source is wide. The hook text from `shortlist.md`, word-by-word captions in their exact words.
4. Stills before the render: `<ken> --video-stills videos/<short-name>-<n> <seconds...>` and look at
   `checks/sheet.jpg` (the speaker's face in frame, nothing in the red safe zones).
5. `<ken> --video-render videos/<short-name>-<n>`, then watch your own output: length with ffprobe, a strip of
   frames, and full-size frames where there's text. A crop that loses the face, a caption that covers it, or a
   clip that starts or ends mid-word gets fixed and rendered again before moving on.

Then send all the reels together: each file by the name the render gave it, with one line each on what it says.
Ask if any needs a change. Anything that couldn't be made as planned is said once, plainly. Videos stay 7 days.

## Rules

- **Their words are exact.** Captions never shorten or paraphrase; fix names and product names against the audio.
- **Nothing is posted** from here. Posting is the `posting` skill, after their yes for each exact reel.
- **Two people talking** (a podcast): cut to whoever speaks the clip's main line, or stack them top and bottom
  (`clips.md` in the `video` skill). Never a crop that shows half of each.
- **A screen recording with a facecam in a corner** (a demo, a class): a 9:16 crop keeps neither. Stack them: the
  part of the screen that matters on top, their face below, both cut with ffmpeg before `--video-cut`.
- **Fail once.** A download, transcription or render that fails is told in one line with the fix, never retried in a
  loop.
