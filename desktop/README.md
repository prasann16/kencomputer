# Ken for Mac

A window onto Ken's engine, `bot.py`: the same engine Telegram uses, owning memory, schedules, voice transcription and (optionally) Telegram, and serving the chat UI from `web/` on `127.0.0.1:7777`. Released builds carry that engine, Python and the Claude CLI inside `Ken.app`, so users install nothing else; in development the app connects to a `bot.py` you run.

The app itself only:

- starts the engine as a background service if it isn't running (and restarts it after an app update)
- signs in with the token in `~/.ken/web-token` (set as a cookie, never in a URL)
- shows the chat, asks macOS for microphone access, keeps a menu-bar icon, and updates itself

First-run setup lives in the engine (`onboarding.py`): Connect Claude runs `claude setup-token`, the same as `install.sh`, and the chat shows voice-model download progress.

Closing the window hides it. Quitting the app leaves the service (and Telegram) running.

## Development

To run this checkout alongside an installed Ken:

```sh
uv venv --python 3.12
uv pip install --python .venv/bin/python -r requirements.txt
./dev.sh
# In another terminal:
npm ci
KEN_HOME="$PWD/.context/ken-local" KEN_WEB_PORT=7788 npm run desktop
```

This uses port 7788 and a separate `.context/ken-local` data directory. In the app,
connect **Claude**, **Codex**, or both under **Settings → AI accounts**. Pick a
brain and model at the top of each chat; new agents can choose either at creation.
Different chats and background jobs can use different providers at the same time.
Choices survive restarts and changing a brain does not require restarting Ken.

Codex uses your existing Codex login; if you are signed out, the setup screen opens ChatGPT
sign-in. An `OPENAI_API_KEY` is also supported. Set `KEN_CODEX_HOME` to use a
separate Codex configuration and credential store, or `CODEX_BIN` to override the
SDK's bundled binary with a compatible runtime. `CODEX_MODEL` selects a model;
otherwise Codex uses its configured default. Stop the development engine with Ctrl-C.

![Claude and Codex connected together in Settings](screenshots/ai-accounts.png)

For the standard installed Ken home and port:

```sh
ken stop                              # free the port if the installed service is running
.venv/bin/python bot.py               # this repo's service; leave TELEGRAM_BOT_TOKEN unset for app-only
npm ci && npm run desktop
```

Existing installations keep Claude as their initial choice. The earlier
`KEN_BRAIN` setting is migrated once; subsequent choices are saved in the app and
take precedence over the environment. Memory, files and Ken's visible transcript
are shared, while model selections and resumable conversations are stored separately.
On switching a chat's brain, Ken supplies the recent transcript as context. Clear
discards both backends' resume IDs while retaining memory and files.

Codex uses full filesystem access and no execution approval prompts, matching
Ken's Claude configuration. Ken's instructions and existing approval workflow
still govern consequential actions. Codex reuses its user configuration, but
Ken disables inherited MCP servers and enables only the agent's selected servers.
Use `KEN_CODEX_HOME` when you want a separate configuration. Ken's built-in tools
run over stdio MCP; custom tools support stdio and streamable HTTP. Legacy SSE
servers must be changed to one of these transports for Codex.

## Build

```sh
npm run build:engine   # bundles bot.py, Python and the Claude CLI into dist/engine-<arch>
npm run fetch:ffmpeg   # ffmpeg for each Mac into dist/ffmpeg-<arch>, so Ken can make clips
npm run pack           # ad-hoc signed dist/desktop/mac*/Ken.app for local testing
```

The packaged app ships the engine: on first launch it moves itself to Applications if
needed and installs a LaunchAgent (`dev.kencomputer.app`) for the bundled engine. A Ken
home that already has a terminal install (`~/.ken/app/bot.py`) keeps using that instead.

## Releasing

The release checks keep a change from breaking Ken somewhere else:

1. **Locked parts.** `requirements.txt` pins the exact version of every package (generated from `requirements.in`). Dev, terminal installs and release builds all install the same versions. The Apple Silicon app also gets `desktop/gpu-voice.txt` (voice notes on the Apple GPU, about 4x faster), which `desktop/build_engine.py` installs with `--no-deps`; to try it in a checkout: `uv pip install --python .venv/bin/python --no-deps -r desktop/gpu-voice.txt`. `KEN_VOICE_MLX=0` turns it off.
2. **Every change is tested.** Pull requests and `main` run `tests/check.sh`: the unit tests, plus a check that Ken's native parts load and can decode a voice note.
3. **A tag builds a draft.** `.github/workflows/release.yml` builds the engine on an Apple Silicon and an Intel runner, runs the same native-parts check inside each bundled engine, then signs, notarizes and uploads Ken to a **draft** GitHub Release.
4. **Stable publishing includes a local check.** One command downloads the draft like a user would, checks macOS accepts it, sends a real chat message and a real voice note to its engine, and publishes only if all of that passes:

```sh
git tag v0.1.2 && git push origin v0.1.2      # wait for the release build
desktop/check-release.sh v0.1.2 --publish
```

Every tagged build is installed on a GitHub M-series Mac and made to update itself before it can be published; `check-release.sh` refuses a build whose workflow failed. (Actions → M1 check does the same for any release on request.)

Download files keep fixed names, so `https://github.com/prasann16/kencomputer/releases/latest/download/Ken-arm64.dmg` (and `Ken-x64.dmg`) always point at the newest release. Installed apps download a published release within four hours and install it the next time their window is closed while Ken is idle.

**Manual betas.** In GitHub, choose **Actions → Publish beta → Run workflow**, select **main**, and leave the version blank to use the next beta (for example, `v0.1.22-beta.1`). An optional explicit version must use `vX.Y.Z-beta.N`, target a version newer than the stable tags, and not go backwards from the latest beta. To retry a failed build, enter its exact tag; it must still point to the selected main commit, or rerun the failed release workflow directly.

The workflow waits for that exact main commit's Mac and Windows tests, creates the beta tag, and starts the signed and notarized release build. After both architectures build and the Mac install, self-update and failed-install recovery checks pass, GitHub automatically publishes the prerelease. If a newer version was tagged during the build, the superseded beta stays a draft. Betas do **not** require the local chat-and-voice check. They never become GitHub's latest stable release; the weekly stable path and its local publish check are unchanged.

Installed apps always follow stable releases. To try a beta, download its DMG from [GitHub Releases](https://github.com/prasann16/kencomputer/releases) and install it over Ken; that Mac moves to the next stable release on its own (it never downgrades). To run the real chat-and-voice check on a beta yourself, use `desktop/check-release.sh <beta-tag>`; adding `--publish` preserves its prerelease status.

**Weekly update.** `.github/workflows/weekly.yml` runs on Mondays: it moves the locked parts to their newest versions (a newer Claude Code above all), runs the tests, and opens or updates a dependency PR. If nothing changed, it does nothing. After that PR is merged, it waits for the merged commit's Mac and Windows tests, tags the next version, starts the release build, and opens an issue naming the publish command. It never pushes directly to protected `main` or tags an unmerged dependency update.

Enable **Settings → Actions → General → Workflow permissions → Allow GitHub Actions to create and approve pull requests** for the weekly PR. GitHub may ask a maintainer to approve workflow runs on that bot-created PR before its checks start. Publishing still requires the Mac release check above.

Repository secrets the release workflow needs:

| Secret | What |
|---|---|
| `MAC_CERT_P12_BASE64` | Developer ID Application certificate exported as .p12, base64-encoded |
| `MAC_CERT_PASSWORD` | Password of that .p12 |
| `APPLE_API_KEY_P8` | Contents of the App Store Connect API key (.p8) used for notarization |
| `APPLE_API_KEY_ID` | That key's ID |
| `APPLE_API_ISSUER` | The issuer ID shown with App Store Connect API keys |

## Tests

```sh
tests/check.sh
```

## Engine updates: beta and stable

Between app builds, Ken's engine and pages update by themselves (`launch.py`, `engine_updates.py`): a small signed package the installed app fetches, tries out and starts at a quiet moment. There are two tracks.

- **Beta**: every change that reaches main and passes its tests, published within minutes by the Engine update workflow.
- **Stable**: what every app follows unless its owner turned on **Settings → Beta updates**. A version goes to stable by itself once it has been on beta for three days.

An app runs the version its track names. Nothing is built or signed to move stable: it is a small file that names one of beta's packages.

```
python desktop/engine_track.py show       # what beta and stable name now, and what is waiting for its three days
python desktop/engine_track.py everyone   # push to everyone now, no waiting: stable gets the exact version beta has
python desktop/engine_track.py undo       # stable goes back to the version before the last push, and beta is held
python desktop/engine_track.py hold       # what is on beta now stays on beta, it does not go to everyone by itself
python desktop/engine_track.py release    # take the hold off
```

**After three days, by itself.** The Engine update workflow looks once an hour (`engine_track.py auto`). Each version's three days start when it lands on beta (the time GitHub recorded for its file there, `1017.json`). The newest version whose three days are over goes to stable, the same way `everyone` sends it. Each version has its own clock. A version younger than three days never goes by itself, and a newer one landing does not start an older one's wait again: the older one still goes when its own three days are over, and the newer one three days after it landed.

**Hold.** `hold` keeps what beta has now, and everything before it, off stable. It lasts until `release` (then it goes at the next hourly look, if its three days are over) or until a newer version lands on beta, which is not held and goes three days after it landed. An `undo` holds too, so the version just taken back is not sent out again an hour later.

Apps look once an hour, so a move reaches every Mac within the hour (plus the wait for a quiet moment). Hosted Ken (a computer in the cloud, `deploy/agent37`) follows the same two tracks from the same two files: it checks out the commit its track names (`hosted_track.py`), looking when it starts and when it has been quiet for two minutes, so a move to stable, a push or an undo reaches it within minutes. It follows stable unless `~/.ken/engine/track` on that computer says `beta`. The undo goes one step back; after it there is nothing more to undo until the next push. All of these are also on **Actions → Engine update → Run workflow**. Apps from before the tracks (0.1.39 and its first engine updates) only move forward: they take the next version that reaches stable, and can be undone from then on.

### What travels with an engine update, and what needs an app build

An engine update is made for the oldest app still out there, and so runs on every app since. `desktop/app-base.json` is that app, read from the real build (0.1.39): its Python, its libraries, every module it can import. When a package is made (`desktop/engine_package.py`), whatever the engine now needs beyond that goes inside it, in `libs/`:

- **A new library** added to `requirements.in` / `requirements.txt`, with the libraries it needs in turn, as long as it is plain Python (esptool and pyserial for the Ken stick were the first).
- **A module of Python itself the app was built without.** A build only packs the modules it saw imported (0.1.39 has no `wave`).

The engine finds them after everything the app has, so an app that already has a library uses its own. Each app proves it before switching: the try-out it gives every update imports what was brought, and an update that fails it is dropped there and the version before keeps running.

An app build is needed only for:

- **The window itself**: `desktop/main.cjs`, `desktop/preload.cjs`, the launcher (`launch.py`), signing. Engine updates keep reaching older windows meanwhile, so a page that uses something new in the window has to cope when it isn't there.
- **A library with a compiled part**, new or as a new piece of Python: it would have to be built and signed for both kinds of Mac.
- **A newer version of a library the app already has**: the app keeps the version it was built with. Say what the engine needs with a floor in `requirements.in` (`aiohttp>=3.14`); the weekly version bumps don't count.
- A new Python.

New versions of Claude Code and Codex need no build either. The app downloads each from PyPI (`runtimes.py`); the build only says which version it starts from (`runtimes.json`). Once a day the Runtimes workflow (`desktop/runtime_pins.py`) takes the newest release of each, starts it and asks it what it offers through Ken's own integration, with the libraries of the oldest app still in use and with main's, and then names it in `runtimes.json` on the beta track's release. A push to everyone copies that file to stable. An app moves to the version its track names in the background, after the same check has passed on that Mac, and keeps the one that worked until then; a release that doesn't answer is dropped there and Ken stays on the one before. That check is the compatibility rule: when a new Codex can no longer be driven by an app's library the workflow fails, nothing is named, and that is when an app build with the newer library is due.

For the second and third, no package is made and the workflow fails naming what couldn't travel, instead of sending apps something they can't run. Then make the build that has it, read it into the base (`desktop/app_base.py`, with `--new`), and release it: apps older than that build stay on their last update until they install it.
