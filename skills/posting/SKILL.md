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

- **The app wants a link to the file** (Instagram's `image_url` or `video_url`, Threads, TikTok, Facebook, LinkedIn's
  `video_url`): `<ken> --library link <file>` keeps it in their Library and prints a link anyone can open for 24 hours.
  Pass that link. Never upload their files to other file-hosting sites.
- **The app wants the file itself** (YouTube uploads, LinkedIn pictures, email attachments): `<ken> --apps-file <file>
  <TOOL_NAME>` prints the object to pass as the tool's file field. If it says that isn't available, their apps need the
  one-time update: ask them to tap Update in Settings → Apps.

## Each app

- **Instagram**: needs a Business or Creator account (if the tools say it isn't one, tell them how to switch in the
  Instagram app: Settings → Account type). Two steps: make the post with the link, wait until the video has finished
  processing (check its status), then publish it.
- **LinkedIn**: a video goes up from its link first, then the post that uses it. A picture goes through `--apps-file`.
- **X**: posting and reading their bookmarks only, and no links in posts.
- **YouTube**: `--apps-file` with the upload tool. Shorts are vertical and under 3 minutes. Use the privacy they asked
  for (unlisted when unsure).
- **TikTok, Threads**: only if connected. If not, say so and offer the post ready to upload themselves.
