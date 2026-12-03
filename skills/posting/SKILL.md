---
name: posting
description: Posting to their own social accounts through their connected apps (Instagram, LinkedIn, X, YouTube, Facebook, Threads, TikTok) - how to hand over a video or picture, what each app needs, and the checks before anything goes live. Use whenever you're about to post, schedule a post, or upload a photo or video to one of their accounts.
---

# Posting

`<ken>` is the exact command in your instructions.

## Every time

- Post only after they said yes to that exact post: the caption and the photo or video. Show the caption first: most
  apps can't edit it after it's live.
- Hashtags as plain `#tag`. Never write them as `%23tag`, even if a tool's description says to: it posts the code.
- When it's live, send them the link to the post, and note what was posted and when in your memory.
- To post later, set a one-time job for that time: the apps post at once.

## Handing over a photo or video

First look at the tool's fields:
- **It has a file field** (like `video_file`, `image_file`, `file`): `<ken> --apps-file <file> <TOOL_NAME>` prints the
  object to pass in it. This is the first choice for every app (Instagram posts and stories, YouTube, LinkedIn
  pictures, attachments). If it says that isn't available, their apps need the one-time update: ask them to tap Update
  in Settings → Apps.
- **It only takes a link** (like `video_url`, `image_url`): `<ken> --library link <file>` keeps it in their Library and
  prints a link anyone can open for 24 hours. Pass that link.
- Never serve files from this computer, open ports or tunnels, or put their files on other file-hosting sites.

## Each app

- **Instagram**: needs a Business or Creator account (if the tools say it isn't one, tell them how to switch in the
  Instagram app: Settings → Account type). Two steps: make the post or story (with the file, or the link), wait until
  the video has finished processing (check its status), then publish it.
- **LinkedIn**: a video goes up first (its file, or its link), then the post that uses it. A picture goes through
  `--apps-file`.
- **X**: posting and reading their bookmarks only, and no links in posts. Reading bookmarks costs real money (X's
  price, from their credits): one read is their 10 newest, about 5¢. Say that before reading, read once per ask, and
  read more only when they ask for more ("another 5¢").
- **YouTube**: `--apps-file` with the upload tool. Shorts are vertical and under 3 minutes. Use the privacy they asked
  for (unlisted when unsure).
- **TikTok, Threads**: only if connected. If not, say so and offer the post ready to upload themselves.
