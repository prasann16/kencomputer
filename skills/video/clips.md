# Clips: several clips into one, or a long video into shorts

## Clips with no talking (outfits, B-roll, a trip, a montage)

Outfit clips, B-roll, a trip, a montage with text on screen: there are no words to cut by, so skip
`--video-cut`. The plan (SKILL.md) still comes first: the order, how long each clip runs, the hook text and every line
on screen. Then, in the background job:

1. Trim each clip and join them in order with ffmpeg into `cut.mp4`, vertical 1080x1920 at 30 fps
   (`scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=30`). Cut on the beat or the movement;
   each clip runs as long as it earns.
2. Write `props.json` yourself: `{"video": "cut.mp4", "durationSeconds": <length>, "words": [], "cuts": [<each join,
   in seconds>]}`, then the `hook` and the text as `design` graphics (`graphics.md`), in their style. Music or a sound:
   `sound.md`.
3. Then check, render and send as for any video (SKILL.md).

## A long video into shorts

A podcast, stream, class or long YouTube video they made, from a file or a link: the `clips` skill finds the 3 to 5
strongest moments, shows them the shortlist, and makes each pick into a reel with this kit, one at a time.

## Vertical crop without the full edit

When they only want it vertical and captioned:

- Speaker in the middle: `ffmpeg -i in.mp4 -vf "crop=ih*9/16:ih,scale=1080:1920" -c:a copy out.mp4`
- Speaker off centre: take a frame (`ffmpeg -ss 5 -i in.mp4 -frames:v 1 f.jpg`), look where the face is, and set
  the crop's x: `crop=ih*9/16:ih:<x>:0`. Two people: pick per clip who's talking, or stack them (top/bottom).
- Then captions in Remotion (`graphics.md`), never burned in with ffmpeg.

Big source files: say where the clips are and, on a computer in the cloud, that videos stay 7 days.
