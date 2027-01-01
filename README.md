# ken ●

**Your assistant, on your computer.**

Ken is an AI assistant that lives on your Mac. Text or talk to it from your desk or your
phone, and it does the work: it reads your email and calendar, browses the web in your
chosen browser, makes files, runs things on a schedule, and checks with you before anything goes
out. It runs on the Claude or ChatGPT subscription you already have, and everything it
knows stays on your computer.

🌐 **[kencomputer.dev](https://kencomputer.dev)**

## Get it

**Mac:** download [Ken for Apple Silicon](https://github.com/prasann16/kencomputer/releases/latest/download/Ken-arm64.dmg)
or [Ken for Intel Macs](https://github.com/prasann16/kencomputer/releases/latest/download/Ken-x64.dmg),
drag it into Applications and open it. Then:

1. **Connect Claude or ChatGPT.** One click signs in with the subscription you already have
   (Claude Pro or Max, or a paid ChatGPT plan through Codex). No API keys, no per-token bills.
2. **Add your phone (optional).** Scan a QR code and Ken is in your Telegram: same Ken, same
   conversation, text or voice notes from anywhere.

Ken updates itself.

**Linux or a server:** one command installs the same Ken, run from the terminal and reached
through Telegram. A $5 VPS is a fine home; it never sleeps there.

```bash
curl -fsSL https://kencomputer.dev/install | bash
```

## What it does

- **One conversation.** Ask for anything in plain words, in the app or on Telegram. Ken does
  the work itself and tells you what it did.
- **Voice notes**, transcribed on your computer (the audio never leaves it).
- **A morning brief** with what matters today, and a **nightly review** that files the day
  into Ken's memory. Pick the times, or add your own scheduled jobs in Brain or by
  just asking.
- **Memory.** Tell Ken something once and it remembers. Everything it knows is in
  **Brain**: who Ken is, what it remembers, and the accounts and passwords you've given it,
  all readable and editable.
- **Projects.** Anything that lasts more than a day (a product, a client, a trip) gets its
  own folder in Ken's workspace. Its `README.md` is the front page: what it is, where things
  are, where it stands, what's waiting. Everything Ken makes for the project (images, PDFs,
  drafts, research, exports) is saved in that folder. Ken reads the page before working on
  the project and updates it after, so it picks up where it left off. It is still the same
  Ken with the same memory of you; only the work is kept apart. Your projects are listed in
  `SOUL.md` under `## Projects` and shown in Brain, where you can read and edit each page
  and open the files beside it.
- **Your tools.** Your signed-in browser, email and calendar connect in
  Settings → Tools. Anything with a CLI, an API or an MCP server, Ken can set up itself;
  [recipes](recipes/) cover the fiddly sign-ins.
- **Optional plugins.** Add Computer Use on Mac to let Claude or ChatGPT through Codex
  see screenshots, click, scroll, type and use keyboard shortcuts in the main chat.
- **Claude and ChatGPT, side by side.** Connect either or both, and pick the AI and model
  for each chat from the menu at the top.
- **Agents.** Ask Ken to give an ongoing job its own agent ("run my newsletter"), with its
  own chat, memory, schedule and tools. Ken, the chief of staff, sees all of them. Rule of
  thumb: work that is for you is a project; something that talks to other people or needs
  its own personality is an agent.
- **Asks first.** Ken checks with you before sending email, posting publicly, merging or
  spending money.
- **Light and dark**, and an optional "keep this Mac awake" so Ken works while you're away.

## Choose a browser

Open **Settings → Tools → Browser** and choose a browser installed on the computer running Ken.
Ken remembers one browser for all chats and scheduled jobs. Chrome is the default.
Switching stops Ken’s previous connection. It leaves the browser’s own permissions unchanged.

- **Chrome, Dia, Edge, Brave, Arc, Vivaldi and Chromium** use the same DevTools connection.
  Click **Connect** and enable **Allow remote debugging** on the page shown. This requires
  Chrome 144+ or a compatible build that offers the switch. Allow access when the browser asks.
- **Safari on Mac** uses Apple Events. Click **Connect** and follow the permission steps,
  then **Check access**. Ken can open dedicated windows, read pages, click and fill forms.
  Cross-site links open in a new Ken window. For redirect-based sign-in, screenshots or other
  DevTools features, choose a compatible Chromium browser. Disconnect in Ken to stop access.
  You can also turn off **Allow JavaScript from Apple Events** in Safari’s Developer settings.

## Requirements

- A Mac (Apple Silicon or Intel) for the app, or macOS/Linux with `git` for the terminal install
- A Claude subscription (Pro or Max) or a paid ChatGPT plan
- Telegram, only if you want Ken on your phone

## Plugins on Mac

Open **Settings → Plugins** to see the tools bundled with Ken and what each can access.
Plugins are off until you add them. Your choices are saved on this Mac.

### Computer Use

Choose **Built-in** or **Freefall** on the Computer Use card, then click **Add to Ken**.
Hide private windows and notifications first. Try asking “Use my Mac to start a new note
in Notes.” You can switch options on the same card or click **Remove** to revoke access.
The first screen request in a reply asks for approval on the Mac, even if you asked from
your phone. Approval lasts for that reply or 15 minutes, whichever ends first. Stop the
reply in Ken to end access sooner. Scheduled jobs and separate agents don't get this tool.
With a plugin installed, a correction that needs the busy main chat queues for a fresh
reply and ends current plugin access. Choose **Send now** to interrupt the reply and
handle the correction immediately. Use **Stop** to interrupt without sending a message.

- **Built-in** is the default. Keep the Mac unlocked and the app on the main display.
  Allow Accessibility and Screen Recording for the process macOS names in System
  Settings → Privacy & Security. You may need to restart Ken and ask again after each
  permission. Leave the pointer in the main display's top-left corner to stop further input.
  Ken skips keyboard input if it can't locate focus on the main display.
- **Freefall** uses a running [Freefall for Mac](https://github.com/walidboulanouar/freefall/releases/tag/v0.6.0).
  Finish setup in Freefall and connect one app to its local brain. Choose Background or
  approve Drive there. Dry Run and Guide allow viewing only. Ken uses Freefall's shared
  view and sends one command at a time through its safety checks. Press Esc twice in
  Freefall to interrupt it and stop the reply in Ken. If Freefall disconnects, Ken stops.

Both drivers require a US or ABC keyboard layout for shortcuts with letters, digits or
punctuation. On other layouts, ask Ken to use menus. Normal text uses Unicode.
If the screen changes significantly before an action, Ken asks the AI to check again.
Pause videos or animations if they keep interrupting the task.

Each screen request and each input can send a screenshot to your selected AI. This can
include your entire main display. Screenshots may be retained in the AI session.
Freefall's own capture, permissions and configured services also apply when you select it.
These controls govern Ken's computer-use tools. Ken still has the terminal access below.
Set `KEN_COMPUTER_USE=0` before starting the engine to disable the plugin and hide its listing.
Source installs need PyAV and NumPy for screen comparisons. Ken hides the listing when
either dependency is missing.

## Privacy and security, honestly

- **It's a real assistant with real access.** Ken runs as your user and can do what you can
  do in a terminal, without asking for each command. That's what makes it able to do things.
  Run it on a computer you're comfortable giving it.
- **Your data stays on your computer.** Conversations, memory, files and passwords live in
  `~/.ken/`, as plain files you can read and delete. Not encrypted at rest, so treat that
  computer like the personal computer it is. Passwords are only readable by you.
- **What leaves it:** your messages go to Claude or ChatGPT to be answered, the same as using
  them directly, and through Telegram if you use Ken on your phone. Anonymous crash reports
  and usage counts, including how much AI each task used (never what you say, your files or
  your logins), can be turned off in Settings → Privacy. [Exactly what's sent](https://kencomputer.dev/privacy).
- **Nothing is reachable from outside.** The app talks to Ken on `127.0.0.1` with a private
  token.
- **Only you.** On Telegram, Ken answers only your account.

## Terminal install: manage it

```
ken open       open Ken in your browser
ken status     is it running?
ken logs       recent activity
ken update     pull the latest version and restart
ken memory     edit what Ken knows about you
ken setup      connect Telegram and Claude again
ken config     edit settings
ken uninstall  remove Ken (keeps your memory & settings)
```

## Development

Ken is one engine (`bot.py`, `engine.py`, `brains.py`) with windows onto it: the chat page in
`web/`, shown in the Mac app (`desktop/`), and Telegram. See the
[desktop guide](desktop/README.md) for running a checkout (`./dev.sh`), building, releasing
and tests (`tests/check.sh`). Setting up servers for someone else? See the
[VPS deployment guide](deploy/README.md).

### Inline cards

Ken can add a card when a comparison, plan, chart or choice helps. Simple answers stay
in text. Run `python3 bot.py --cards` in a terminal to see the model's compact guide.
The shared [catalog](web/cards/catalog.json) lists columns in order. The engine validates
literal OpenUI rows and saves a readable transcript alongside each card. The web and
desktop apps load the local parser and Preact components on demand. Telegram gets the
transcript. Card state lasts while the message is mounted. Choices and form entries only
fill a draft. Sending a reply and approving an action still use Ken's usual controls.

The parser is vendored to keep Node out of Python installs. To rebuild after a version
change, run `npm ci --ignore-scripts && npm run build` inside `tools/cards`. Check in the
generated JS and licenses. From there, `CHROMIUM=/path/to/headless-shell node browser.mjs`
exercises the catalog and chat interactions against fixtures without calling an AI.

## License

MIT, no warranty. Built by [Prasann](https://x.com/prasann_pandya), who talks to his Ken every day.
