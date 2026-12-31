"""Chat always on: the real chat page, in a real (headless) Chrome, against a real Ken engine (a stand-in AI), must
show the conversation and get a reply whatever else goes wrong. Runs in CI before any change merges, and before every
website deploy (ken-hosted's build runs it on the screens it ships). Each case is something that broke chat for real:

  normal       the chat opens, a message sent from the box gets Ken's reply
  pictures     a chat full of pictures that load late still ends on the last message (2026-11-11)
  extras_fail  every request but the chat itself fails (settings, limits, lists, apps...): chat still shows and sends
  restarting   Ken answers nothing for 8 seconds (waking, updating): the chat appears once it's back, no error bar
  noisy_page   a browser extension throws "Script error." over and over: no error bar, no flood of reports (2026-11-12)
  not_data     the list of chats comes back as the host's web page (Ken's computer waking), and a bad copy of it was
               kept in the browser: the page never trusts either, the chat shows and sends (blank page, 2026-12-05)
  voice_keys   recording a voice note on a computer: Enter sends it (as it sends a typed message), Escape cancels
               it, and the recording keeps room around its time (2026-12-05)
  old_files    a chat with files sent long ago, and the files list answers before the chat: no file card shows while
               the chat is coming in, then vanishes (cards flashed on every open, 2026-12-07)
  reels        Ken sends four reels in one reply: each shows its own picture at once, not a black box (2026-12-09)
  any_file     a file of a kind the page doesn't know (a Wi-Fi profile) has a Download button that gets it, and a computer
               with no microphone says so plainly, not "Invalid constraint" (2026-12-22)
  quiet_page   an open, connected page stops re-asking every 15 seconds (98% of the site's requests, 2026-11-12), and
               a new message from Ken still shows at once over the live line

Skipped where there's no Chrome."""
import asyncio
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web as aioweb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

CHROME = next((p for p in (
    os.environ.get("KEN_CHECK_CHROME", ""),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    shutil.which("google-chrome") or "", shutil.which("chromium") or "", shutil.which("chromium-browser") or "",
) if p and Path(p).exists()), "")

pytestmark = pytest.mark.skipif(not CHROME, reason="no Chrome on this computer")

# The chat itself: everything else may fail and chat must still work.
CHAT = ("/api/chats/home", "/api/chats/home/messages", "/api/events", "/api/file")


def png(width: int, height: int, shade: int) -> bytes:
    raw = b"".join(b"\x00" + bytes([shade, 120, 200]) * width for _ in range(height))
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class Ken:
    """A Ken engine with a stand-in AI behind its real web server, misbehaving the way a case says."""

    def __init__(self, case: str, home: Path):
        from engine import Engine, HOME
        from test_engine import FakeBrain
        from web import WebApp
        self.case, self.reports, self.started, self.chat_loads = case, 0, time.monotonic(), 0
        home.mkdir(parents=True, exist_ok=True)
        e = Engine(home, FakeBrain())
        e.configure_home(home / "work", lambda: "KEN SOUL", lambda: "KEN AT WORK")
        e.agents_dir.mkdir(); e.requests_dir.mkdir()
        pics = home / "work" / "pics"
        pics.mkdir(parents=True)
        if case == "old_files":  # 100 messages, files sent with the early ones, all before the last 40
            folder = e.files_dir(HOME)
            folder.mkdir(parents=True, exist_ok=True)
            for i in range(100):
                sent = [f"voice-{i}.webm", f"photo-{i}.png"] if i < 30 and i % 3 == 0 else []
                for name in sent:
                    (folder / name).write_bytes(b"x")
                e.log_message(HOME, "you" if i % 2 == 0 else "ken", f"Old message {i}", **({"files": sent} if sent else {}))
        for i in range(12):
            text = f"Message {i}: here's the plan for step {i}." if i % 2 else f"Can you do step {i}?"
            if case == "pictures" and i % 2:
                (pics / f"p{i}.png").write_bytes(png(300, 400, 20 * (i % 10)))
                text += f" Here it is: `{pics}/p{i}.png`"
            e.log_message(HOME, "ken" if i % 2 else "you", text)
        if case == "card_reply":
            text, display = e._reply(HOME, 'Choose a time.\n```ken-ui\nroot = Card("/coffee", [a])\n'
                                     'a = Choices([["Morning","9 am"],["Morning","11 am"]])\n```')
            e.log_message(HOME, "ken", text, **display)
        if case == "voice_keys":
            text, display = e._reply(HOME, 'Choose a city.\n```ken-ui\nroot = Card("Travel", [a])\na = Form([["City","text"]])\n```')
            e.log_message(HOME, "ken", text, **display)
        if case == "reels":
            for n in range(4):
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size=360x640:rate=30:duration=1",
                                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-metadata", f"title=clip {n}", str(pics / f"clip{n}.mp4")], check=True)
            e.log_message(HOME, "ken", "Four clips:\n" + "\n".join(f"`{pics}/clip{n}.mp4`" for n in range(4)))
        if case == "any_file":
            made = home / "work" / "files"
            made.mkdir(parents=True)
            for name in ("Home-WiFi.mobileconfig", "Budget.numbers", "notes.md"):
                (made / name).write_bytes(b"made by Ken")
            e.log_message(HOME, "ken", f"1. Download this file:\n\n`{made}/Home-WiFi.mobileconfig`\n\n2. Double-click it.\n\n"
                          f"{made}/Budget.numbers\n\n`{made}/notes.md`\n\nSaved in `{made}/Other.sketchfile` too.\n\n"
                          "https://kencomputer.dev/m/dS8xMTIy.1798034400.G8zj2qRj12n-")
        self.engine = e
        setup = None
        if case == "credits":  # a plan with Ken AI credits, their own Claude connected too (the test sets the sign-ins)
            import onboarding
            from test_engine import FakeBrain as Other

            async def reopen():
                for pid in [p for p in e.chats if not e.chat_busy(p)]:
                    await e.chats.pop(pid).close()
            e.brain.name, e.brains = "claude", {"claude": e.brain, "codex": Other()}
            e.credits_model = lambda backend: "claude-haiku-5-5" if backend == "claude" and onboarding.included_ai_in_use() else ""
            e.usable_brains = lambda: ["claude", "codex"]
            e.model_choices = lambda backend: asyncio.sleep(0, ["gpt-test"] if backend == "codex" else ["claude-haiku-5-5"] if e.credits_model(backend) else ["claude-opus-5-5"])
            chatgpt = type("ChatGPT", (), {"active": False, "status": lambda self: {"connected": True}, "stop": lambda self: None})()
            setup = onboarding.BrainOnboarding({"claude": onboarding.Onboarding(home, lambda: True, reopen, lambda: True), "codex": chatgpt}, lambda: e.backend(HOME))
            onboarding.use_included_ai()
        self.app = WebApp(e, home, rev="check", setup=setup, transcribe=(lambda path: "Are you there?") if case in ("voice_keys", "any_file") else None)
        built = self.app.build()
        built.middlewares.insert(0, self.misbehave)
        self.built = built

    @aioweb.middleware
    async def misbehave(self, request, handler):
        path = request.path
        if path == "/api/ui-error":
            self.reports += 1
        if path == "/api/chats/home" and request.method == "GET":
            self.chat_loads += 1
        if self.case == "restarting" and path.startswith("/api/") and time.monotonic() - self.started < 8:
            return aioweb.Response(status=502, text="Ken is restarting")
        if self.case == "extras_fail" and path.startswith("/api/") and not path.startswith(CHAT) and path != "/api/ui-error":
            return aioweb.json_response({"error": "broken on purpose"}, status=500)
        if self.case == "not_data" and path == "/api/chats":
            return aioweb.Response(text="<!doctype html><title>Updating Ken</title>", content_type="text/html")
        if self.case == "old_files" and path == "/api/chats/home" and self.chat_loads > 1:
            await asyncio.sleep(2)  # the files list answers first, while the chat is still coming in
        if self.case == "pictures" and path == "/api/file":
            await asyncio.sleep(1.5)  # pictures arrive after the chat has been placed
        return await handler(request)


class Chrome:
    """Headless Chrome over its DevTools protocol: just what the cases need."""

    startup_failure = None
    proc = None

    async def open(self, session: aiohttp.ClientSession):
        # A blocked launch can raise a macOS crash dialog for every test. Fail the
        # first case, then leave the browser alone for the rest of this run.
        if Chrome.startup_failure:
            pytest.skip(Chrome.startup_failure)
        if sys.platform == "darwin" and os.environ.get("CODEX_SANDBOX") == "seatbelt":
            Chrome.startup_failure = "Run the Chrome tests outside the macOS command sandbox. It blocks app registration."
            pytest.fail(Chrome.startup_failure)
        try:
            await self._start(session)
        except Exception as exc:
            Chrome.startup_failure = f"Chrome startup failed: {exc!r}"
            raise

    async def _start(self, session: aiohttp.ClientSession):
        self.profile = tempfile.mkdtemp(prefix="ken-check-chrome-")
        self.proc = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                                      "--window-size=1200,800", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", f"--user-data-dir={self.profile}", "--remote-debugging-port=0", "about:blank"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.next_id, self.waiting, self.errors = 0, {}, []

        port_file = Path(self.profile) / "DevToolsActivePort"
        for _ in range(100):
            if self.proc.poll() is not None:
                raise RuntimeError(f"Chrome exited during startup (status {self.proc.returncode})")
            if port_file.exists() and port_file.read_text().strip():
                break
            await asyncio.sleep(0.1)
        else:
            raise TimeoutError("Chrome did not start its debugging port within 10 seconds")
        port = port_file.read_text().split()[0]
        for _ in range(50):
            pages = [t for t in await (await session.get(f"http://127.0.0.1:{port}/json/list")).json() if t["type"] == "page"]
            if pages:
                break
            await asyncio.sleep(0.1)
        else:
            raise TimeoutError("Chrome started without a debuggable page")
        self.ws = await session.ws_connect(pages[0]["webSocketDebuggerUrl"], max_msg_size=0)
        self.reader = asyncio.ensure_future(self.read())
        await self.call("Runtime.enable")
        await self.call("Page.enable")

    async def read(self):
        async for msg in self.ws:
            data = json.loads(msg.data)
            if "id" in data and data["id"] in self.waiting:
                self.waiting.pop(data["id"]).set_result(data)
            elif data.get("method") == "Runtime.exceptionThrown":
                d = data["params"]["exceptionDetails"]
                self.errors.append((d.get("exception") or {}).get("description") or d.get("text"))

    async def call(self, method, **params):
        self.next_id += 1
        done = asyncio.get_running_loop().create_future()
        self.waiting[self.next_id] = done
        await self.ws.send_json({"id": self.next_id, "method": method, "params": params})
        return (await asyncio.wait_for(done, 20)).get("result", {})

    async def eval(self, expression):
        r = await self.call("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        return (r.get("result") or {}).get("value")

    async def until(self, expression, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if await self.eval(expression):
                return True
            await asyncio.sleep(0.25)
        return False

    async def close(self):
        if hasattr(self, "ws"):
            self.reader.cancel()
            await self.ws.close()
        if self.proc:
            self.proc.kill()  # this Chrome only, never the person's own
            self.proc.wait(timeout=10)
        if hasattr(self, "profile"):
            shutil.rmtree(self.profile, ignore_errors=True)


MESSAGES = "document.querySelectorAll('.conversation-body .msg').length"
ERROR_BAR = "!!document.getElementById('page-error')"
GAP = "(() => { const b = document.querySelector('.conversation-body .scroll'); return b ? b.scrollHeight - b.scrollTop - b.clientHeight : 9999; })()"
SEND = """(() => {
  const box = document.querySelector('.chat-bottom textarea');
  if (!box) return false;
  Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(box, 'Are you there?');
  box.dispatchEvent(new Event('input', { bubbles: true }));
  return true;
})()"""
CLICK_SEND = "(() => { const b = document.querySelector('.chat-bottom button[aria-label=\"Send\"]'); if (!b || b.disabled) return false; b.click(); return true; })()"
REPLIED = "[...document.querySelectorAll('.conversation-body .msg')].some((m) => m.textContent.includes('Are you there?')) && [...document.querySelectorAll('.conversation-body .msg')].some((m) => m.textContent.includes('did it'))"


async def open_chat(case: str, tmp_path: Path):
    ken = Ken(case, tmp_path / "home")
    runner = aioweb.AppRunner(ken.built)
    await runner.setup()
    site = aioweb.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    if case == "plugins":
        ken.engine.plugins.connect(f"http://127.0.0.1:{port}", ken.app.token)
    session = aiohttp.ClientSession()
    chrome = Chrome()

    async def close():
        await chrome.close()
        await session.close()
        await runner.cleanup()
    try:
        await chrome.open(session)
        await chrome.call("Page.navigate", url=f"http://127.0.0.1:{port}/login?token={ken.app.token}")
    except BaseException:
        await close()
        raise
    return ken, chrome, close


async def sends_and_gets_a_reply(chrome: Chrome):
    assert await chrome.until(SEND, 5), "no message box"
    assert await chrome.until(CLICK_SEND, 5), "couldn't send"
    assert await chrome.until(REPLIED, 10), "sent, but no reply showed"


async def test_chrome_handshake_failure_stops_relaunches(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    monkeypatch.delenv("CODEX_SANDBOX", raising=False)
    monkeypatch.setattr(Chrome, "startup_failure", None)
    process = Mock()
    process.poll.return_value = None

    def launch(args, **kwargs):
        profile = next(arg.split("=", 1)[1] for arg in args if arg.startswith("--user-data-dir="))
        (Path(profile) / "DevToolsActivePort").write_text("12345")
        return process

    start = Mock(side_effect=launch)
    monkeypatch.setattr(subprocess, "Popen", start)
    session = Mock(get=AsyncMock(side_effect=ConnectionRefusedError("handshake failed")))
    chrome = Chrome()
    try:
        with pytest.raises(ConnectionRefusedError):
            await chrome.open(session)
        with pytest.raises(pytest.skip.Exception, match="handshake failed"):
            await Chrome().open(session)
        start.assert_called_once()
    finally:
        await chrome.close()


async def test_normal(tmp_path):
    ken, chrome, close = await open_chat("normal", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10), "the chat didn't show"
        await sends_and_gets_a_reply(chrome)
        assert not chrome.errors, chrome.errors
        assert not await chrome.eval(ERROR_BAR)
    finally:
        await close()


async def test_settings_keeps_the_whole_back_button_clickable(tmp_path):
    """Electron's drag regions ignore z-index. Check the CSS as well as dispatching real pointer clicks."""
    ken, chrome, close = await open_chat("normal", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10)
        await chrome.eval("document.documentElement.dataset.desktop = 'darwin'")
        for width, x, y in [(1440, .5, .5), (900, .1, .5), (900, .9, .5), (900, .5, .15), (900, .5, .85)]:
            await chrome.call("Emulation.setDeviceMetricsOverride", width=width, height=600, deviceScaleFactor=1, mobile=False)
            await chrome.eval("document.querySelector('.side-settings').click()")
            assert await chrome.until("!!document.querySelector('.sp-tabs')", 5)
            assert await chrome.eval("""['.chat-top', '.chat-list-head'].every(s =>
                getComputedStyle(document.querySelector(s)).webkitAppRegion !== 'drag') &&
                [...document.querySelectorAll('.sp-top button')].every(b => getComputedStyle(b).webkitAppRegion === 'no-drag')""")
            assert await chrome.eval("document.querySelector('.main').inert && document.querySelector('.chat-list').inert")
            left, top, w, h = await chrome.eval("""(() => {
                const b = document.querySelector('.sp-top .btn').getBoundingClientRect();
                return [b.left, b.top, b.width, b.height];
            })()""")
            assert h >= 38
            for event in ("mousePressed", "mouseReleased"):
                await chrome.call("Input.dispatchMouseEvent", type=event, x=left + w*x, y=top + h*y, button="left", clickCount=1)
            assert await chrome.until("!document.querySelector('.settings-page') && !document.querySelector('.main').inert", 3)
            assert await chrome.eval("getComputedStyle(document.querySelector('.chat-top')).webkitAppRegion === 'drag'")
        assert not chrome.errors, chrome.errors
    finally:
        await close()


async def test_settings_keyboard_and_narrow_layout(tmp_path):
    ken, chrome, close = await open_chat("normal", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10)
        await chrome.call("Emulation.setDeviceMetricsOverride", width=320, height=640, deviceScaleFactor=1, mobile=True)
        await chrome.eval("location.hash = '#/settings'")
        assert await chrome.until("!!document.querySelector('.sp-tabs')", 5)
        await chrome.eval("document.querySelector('.sp-tabs .on').focus()")
        assert await chrome.eval("""document.activeElement.dispatchEvent(new KeyboardEvent('keydown',
            {key: 'ArrowLeft', altKey: true, cancelable: true, bubbles: true}))""")
        for key, tab in [('End', 'Account'), ('ArrowLeft', 'Tools'), ('Home', 'AI')]:
            await chrome.call("Input.dispatchKeyEvent", type="keyDown", key=key)
            assert await chrome.until(f"document.activeElement.matches('.sp-tabs .on') && document.activeElement.textContent === '{tab}'", 3)
            assert await chrome.eval("['.sp-tabs', '.settings-page'].every(s => { const el = document.querySelector(s); return el.scrollWidth <= el.clientWidth; })")
            if tab == 'Tools':  # This server doesn't have connections. The rest of Settings still works.
                assert await chrome.until("document.querySelector('#set-tools')?.textContent.includes('unavailable')", 3)
        await chrome.call("Input.dispatchKeyEvent", type="keyDown", key="Escape")
        assert await chrome.until("!document.querySelector('.settings-page')", 3)
        assert not chrome.errors and not ken.reports
    finally:
        await close()


async def test_plugin_catalog(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import ken_plugins

    monkeypatch.setattr(ken_plugins, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.delenv("KEN_COMPUTER_USE", raising=False)
    ken, chrome, close = await open_chat("plugins", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10)
        await chrome.call("Emulation.setDeviceMetricsOverride", width=320, height=640, deviceScaleFactor=1, mobile=True)
        await chrome.eval("location.hash = '#/settings'")
        assert await chrome.until("!!document.querySelector('.sp-tabs')", 5)
        await chrome.eval("[...document.querySelectorAll('.sp-tabs button')].find(b => b.textContent === 'Plugins').click()")
        button = "document.querySelector('#set-plugins .plugin-head button')"
        assert await chrome.until(f"{button}?.textContent.includes('Add to Ken')", 5)
        assert not ken.engine.plugins.installed
        await chrome.eval(f"{button}.click()")
        assert await chrome.until(f"{button}?.textContent.includes('Remove')", 5)
        assert ken.engine.plugins.installed["computer"].option == "builtin"
        await chrome.eval("""[...document.querySelectorAll('#set-plugins [role=radio]')]
                          .find(b => b.textContent === 'Freefall').click()""")
        assert await chrome.until("document.querySelector('#set-plugins [aria-checked=true]')?.textContent === 'Freefall'", 5)
        assert ken.engine.plugins.installed["computer"].option == "freefall"
        assert await chrome.eval("['.sp-tabs', '.settings-page'].every(s => { const el = document.querySelector(s); return el.scrollWidth <= el.clientWidth; })")
        await chrome.eval(f"{button}.click()")
        assert await chrome.until(f"{button}?.textContent.includes('Add to Ken')", 5)
        assert not ken.engine.plugins.installed
        assert not chrome.errors and not ken.reports
    finally:
        await close()


async def test_ask_ken_from_agent_settings_stays_on_the_home_reply(tmp_path):
    from types import SimpleNamespace

    ken, chrome, close = await open_chat("normal", tmp_path)
    try:
        ken.app.connections = SimpleNamespace(status=lambda: {"emails": [], "calendars": []})
        assert await chrome.until(f"{MESSAGES} >= 12", 10)
        agent = ken.engine.create_agent("Travel planning")
        await chrome.eval(f"location.hash = '#/p/{agent['id']}'")
        assert await chrome.until("document.querySelector('.chat-empty')?.textContent.includes('Travel planning')", 5)
        await chrome.eval("document.querySelector('.side-settings').click()")
        assert await chrome.until("!!document.querySelector('.sp-tabs')", 5)
        await chrome.eval("[...document.querySelectorAll('.sp-tabs button')].find(b => b.textContent === 'Tools').click()")
        assert await chrome.until("!!document.querySelector('.tool-add-btn')", 5)
        await chrome.eval("document.querySelector('.tool-add-btn').click()")
        assert await chrome.until("!!document.querySelector('.tool-add input')", 3)
        await chrome.eval("document.querySelector('.tool-add input').focus()")
        await chrome.call("Input.insertText", text="DemoTool")
        assert await chrome.until("!!document.querySelector('.tool-add .primary:enabled')", 3)
        await chrome.eval("document.querySelector('.tool-add .primary').click()")
        assert await chrome.until("""['Add DemoTool as a tool', 'did it'].every(text =>
            document.querySelector('.conversation-body')?.textContent.includes(text))""", 10)
        assert await chrome.eval("location.hash") == "#/"
        assert not chrome.errors, chrome.errors
    finally:
        await close()


async def test_new_agent_draft_and_command_menu(tmp_path):
    ken, chrome, close = await open_chat("normal", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10)
        agent = ken.engine.create_agent("Travel planning")
        ken.engine.ai_warning = lambda pid: "Near the limit"
        await chrome.eval(f"location.hash = '#/p/{agent['id']}'")
        assert await chrome.until("document.querySelector('.chat-empty')?.textContent.includes('Travel planning')", 5)
        await chrome.eval("document.querySelector('.composer textarea').focus()")
        await chrome.call("Input.insertText", text="/mo")
        assert await chrome.until("!!document.querySelector('.command-list')", 3)
        await chrome.call("Input.dispatchKeyEvent", type="keyDown", key="Escape")
        assert await chrome.until("!document.querySelector('.command-list')", 3)
        assert await chrome.until("!!document.querySelector('.chat-top .ai-warn')", 5)
        await chrome.eval("document.querySelector('.chat-top .ai-warn').click()")
        assert await chrome.until("!!document.querySelector('.sp-tabs')", 5)
        assert await chrome.eval("document.querySelector('.composer textarea').value === '/mo'")
        await chrome.eval("document.querySelector('.sp-tabs button:last-child').click()")
        for visit in range(2):
            if visit:
                await chrome.eval("history.forward()")
                assert await chrome.until("!!document.querySelector('#set-account')", 3)
            await chrome.eval("document.querySelector('.sp-top .btn').click()")
            assert await chrome.until("!document.querySelector('.settings-page')", 3)
            assert await chrome.eval("location.hash") == f"#/p/{agent['id']}"
            assert await chrome.eval("document.querySelector('.composer textarea').value === '/mo'")
        assert not chrome.errors, chrome.errors
    finally:
        await close()


async def test_pictures_end_on_the_last_message(tmp_path):
    ken, chrome, close = await open_chat("pictures", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10), "the chat didn't show"
        assert await chrome.until("[...document.querySelectorAll('.msg-media img')].filter((i) => i.complete && i.naturalWidth).length >= 3", 15), \
            "the pictures didn't load"
        await asyncio.sleep(1)
        assert await chrome.eval(GAP) < 40, f"not on the last message once the pictures loaded ({await chrome.eval(GAP)}px above it)"
        assert not chrome.errors, chrome.errors
    finally:
        await close()


async def test_chat_works_when_everything_else_fails(tmp_path):
    ken, chrome, close = await open_chat("extras_fail", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10), "the chat didn't show while settings, limits and lists failed"
        await sends_and_gets_a_reply(chrome)
        assert not chrome.errors, chrome.errors
        assert not await chrome.eval(ERROR_BAR)
    finally:
        await close()


async def test_chat_comes_back_after_ken_restarts(tmp_path):
    ken, chrome, close = await open_chat("restarting", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 30), "the chat never came back after Ken restarted"
        await sends_and_gets_a_reply(chrome)
        assert not chrome.errors, chrome.errors
        assert not await chrome.eval(ERROR_BAR)
    finally:
        await close()


async def test_a_noisy_browser_extension_changes_nothing(tmp_path):
    ken, chrome, close = await open_chat("noisy_page", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10), "the chat didn't show"
        await chrome.eval("for (let i = 0; i < 50; i++) window.dispatchEvent(new ErrorEvent('error', { message: 'Script error.' }))")
        await chrome.eval("for (let i = 0; i < 50; i++) window.dispatchEvent(new ErrorEvent('error', { message: 'boom', error: new Error('boom') }))")
        await asyncio.sleep(1)
        assert ken.reports == 1, f"{ken.reports} error reports sent (one real error, sent once, is right)"
        await sends_and_gets_a_reply(chrome)
    finally:
        await close()


async def test_an_open_page_listens_instead_of_asking(tmp_path):
    from engine import HOME
    ken, chrome, close = await open_chat("quiet_page", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10), "the chat didn't show"
        await asyncio.sleep(2)
        before = ken.chat_loads
        await asyncio.sleep(33)  # two 15-second rounds
        assert ken.chat_loads == before, f"asked for the chat {ken.chat_loads - before} more times while connected"
        ken.engine.log_message(HOME, "ken", "Pushed over the live line")
        assert await chrome.until("document.body.textContent.includes('Pushed over the live line')", 5), \
            "a new message from Ken didn't show without asking"
        assert not chrome.errors, chrome.errors
    finally:
        await close()


async def test_a_chat_list_that_isnt_a_list_never_breaks_the_page(tmp_path):
    ken, chrome, close = await open_chat("not_data", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10), "the chat didn't show"
        # A bad copy of the list kept from before (an object, not a list), then the page is opened again.
        await chrome.eval("localStorage.setItem('ken-cache:chats', JSON.stringify({ error: 'waking' }))")
        await chrome.call("Page.reload")
        await asyncio.sleep(1)
        assert await chrome.until(f"{MESSAGES} >= 12", 10), "the chat didn't show after a bad list was kept"
        await sends_and_gets_a_reply(chrome)
        assert not chrome.errors, chrome.errors
        assert not await chrome.eval(ERROR_BAR)
        assert ken.reports == 0, f"{ken.reports} error reports"
    finally:
        await close()


async def test_any_file_ken_hands_over_downloads_and_no_microphone_is_said_plainly(tmp_path):
    ken, chrome, close = await open_chat("any_file", tmp_path)
    try:
        assert await chrome.until("document.querySelectorAll('.file-card').length > 0", 10), "no file card"
        cards = await chrome.eval("[...document.querySelectorAll('.file-card')].map((a) => a.download)")
        assert sorted(cards) == ["Budget.numbers", "Home-WiFi.mobileconfig"], cards
        got = await chrome.eval("(async () => { const a = [...document.querySelectorAll('.file-card')].find((x) => x.download.startsWith('Home'));"
                                " const r = await fetch(a.href); return [r.status, r.headers.get('content-disposition'), await r.text()]; })()")
        assert got[0] == 200 and got[1].startswith("attachment") and got[2] == "made by Ken", got
        last = "[...document.querySelectorAll('.conversation-body .msg')].at(-1)"
        assert "/work/files/" not in await chrome.eval(f"{last}.textContent"), "a path on Ken's computer shows"
        links = await chrome.eval(f"[...{last}.querySelectorAll('.file-link')].map((a) => a.textContent)")
        assert links == ["notes.md", "Other.sketchfile"], links  # opened from the text, not a card each
        if os.environ.get("KEN_CHECK_SHOT"):
            import base64
            shot = await chrome.call("Page.captureScreenshot", format="png")
            Path(os.environ["KEN_CHECK_SHOT"]).write_bytes(base64.b64decode(shot["data"]))
        await chrome.eval("navigator.mediaDevices.getUserMedia = () => Promise.reject(new DOMException('Invalid constraint', 'OverconstrainedError'))")
        assert await chrome.until(START, 5), "no mic button"
        assert await chrome.until("document.body.textContent.includes('No microphone was found')", 5), "no plain words"
        assert not await chrome.eval("document.body.textContent.includes('Invalid constraint')")
        assert not chrome.errors, chrome.errors
    finally:
        await close()


RECORDING = "!!document.querySelector('.chat-bottom .recording-input .live-wave')"
HEARD = "(() => { const b = document.querySelector('.chat-bottom button[aria-label=\"Send\"]'); return !!b && !b.disabled; })()"
START = "(() => { const b = document.querySelector('.chat-bottom button[aria-label=\"Voice\"]'); if (!b) return false; b.click(); return true; })()"
VOICE_NOTES = "document.querySelectorAll('.conversation-body .voice-note').length"


async def press(chrome: Chrome, key: str):
    code = 13 if key == "Enter" else 27
    extra = {"text": "\r"} if key == "Enter" else {}
    await chrome.call("Input.dispatchKeyEvent", type="keyDown", key=key, code=key, windowsVirtualKeyCode=code, **extra)
    await chrome.call("Input.dispatchKeyEvent", type="keyUp", key=key, code=key, windowsVirtualKeyCode=code)


async def test_card_draft_is_a_message_even_with_a_slash_title(tmp_path):
    ken, chrome, close = await open_chat("card_reply", tmp_path)
    try:
        assert await chrome.until("document.querySelectorAll('.kc-options button').length === 2", 10)
        await chrome.eval("document.querySelectorAll('.kc-options button')[1].click()")
        assert await chrome.until("!!document.querySelector('.kc-btn:enabled')", 5)
        await chrome.eval("document.querySelector('.kc-btn').click()")
        draft = "Re: /coffee — Morning (11 am)"
        assert await chrome.until(f"document.querySelector('.chat-bottom textarea').value === {json.dumps(draft)}", 5)
        assert not any(m["text"] == draft for m in ken.engine.messages("home"))
        assert await chrome.until(CLICK_SEND, 5)
        assert await chrome.until("document.body.innerText.includes('did it')", 10)
        assert ken.engine.messages("home")[-2]["text"] == draft
        assert not chrome.errors, chrome.errors
    finally:
        await close()


async def test_voice_note_keys(tmp_path):
    ken, chrome, close = await open_chat("voice_keys", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10), "the chat didn't show"
        # Escape cancels: the recording goes away and nothing is sent.
        assert await chrome.until(START, 5), "no mic button"
        assert await chrome.until(RECORDING, 5), "didn't start recording"
        room = await chrome.eval("""(() => {
          const wave = document.querySelector('.recording-input .live-wave').getBoundingClientRect();
          const time = document.querySelector('.recording-input .voice-time').getBoundingClientRect();
          const send = document.querySelector('.chat-bottom button[aria-label="Send"]').getBoundingClientRect();
          return { wave: time.left - wave.right, send: send.left - time.right };
        })()""")
        assert room["wave"] >= 16 and room["send"] >= 12, f"the recording's time is squeezed: {room}"
        await press(chrome, "Escape")
        assert await chrome.until(f"!{RECORDING}", 5), "Escape didn't cancel the recording"
        await asyncio.sleep(1)
        assert await chrome.eval(VOICE_NOTES) == 0, "a cancelled recording was sent"
        # Enter sends once the microphone has been heard, unless the key belongs to a card.
        assert await chrome.until(START, 5), "no mic button after cancelling"
        assert await chrome.until(RECORDING, 5), "didn't start recording again"
        assert await chrome.until(HEARD, 10), "the microphone was never heard"
        assert await chrome.until("!!document.querySelector('.kc input')", 5), "the card didn't load"
        await chrome.eval("document.querySelector('.kc input').focus()")
        assert await chrome.eval("document.activeElement.matches('.kc input')")
        await press(chrome, "Enter")
        await asyncio.sleep(0.3)
        assert await chrome.eval(RECORDING), "Enter in a card sent the voice note"
        assert await chrome.eval(VOICE_NOTES) == 0
        await chrome.eval("document.activeElement?.blur()")
        await press(chrome, "Enter")
        assert await chrome.until(f"!{RECORDING}", 5), "Enter didn't send the recording"
        assert await chrome.until(f"{VOICE_NOTES} == 1", 10), "Enter ended the recording but no voice note showed"
        assert await chrome.until(REPLIED, 15), "the voice note got no reply"
        assert not chrome.errors, chrome.errors
        assert not await chrome.eval(ERROR_BAR)
    finally:
        await close()


async def test_files_sent_long_ago_never_flash_as_cards(tmp_path):
    ken, chrome, close = await open_chat("old_files", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 40", 10), "the chat didn't show"
        # Opened again: the copy kept from last time shows first, the chat comes in 2 seconds later.
        await chrome.call("Page.addScriptToEvaluateOnNewDocument", source="""window.__cards = 0; (function tick() {
          window.__cards = Math.max(window.__cards, document.querySelectorAll('.chat-file').length); requestAnimationFrame(tick); })();""")
        await chrome.call("Page.reload")
        await asyncio.sleep(1)
        assert await chrome.eval(f"{MESSAGES} <= 52"), "not showing the kept copy first (the case doesn't test the flash)"
        assert await chrome.eval("window.__cards") == 0, "file cards showed while the kept copy was on screen"
        assert await chrome.until(f"{MESSAGES} >= 100", 10), "the whole chat didn't come in"
        await asyncio.sleep(1)
        assert await chrome.eval("window.__cards") == 0, f"{await chrome.eval('window.__cards')} file cards flashed while the chat came in"
        assert not chrome.errors, chrome.errors
    finally:
        await close()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
async def test_reels_ken_sends_show_their_picture_not_a_black_box(tmp_path):
    """Ken sent four clips and the chat showed four black boxes until each video had loaded (owner, 2026-12-09). Each
    video has its picture in its place from the start, and the chat still sends."""
    ken, chrome, close = await open_chat("reels", tmp_path)
    try:
        videos = "[...document.querySelectorAll('.msg-media video')]"
        assert await chrome.until(f"{videos}.length === 4", 10), "the four clips didn't show"
        assert await chrome.eval(f"{videos}.every((v) => v.poster.includes('/api/poster?path=') && v.poster.includes('clip'))")
        await chrome.eval(f"window.pictures = 0; {videos}.forEach((v) => {{ const i = new Image(); i.onload = () => {{ if (i.naturalWidth === 360) window.pictures++; }}; i.src = v.poster; }})")
        assert await chrome.until("window.pictures === 4", 15), "a clip's picture didn't load"
        assert len(list(ken.app.previews.glob("*.jpg"))) == 4
        await sends_and_gets_a_reply(chrome)
        assert not await chrome.eval(ERROR_BAR)
        assert not chrome.errors, chrome.errors
    finally:
        await close()


async def test_a_bots_page_shows_its_own_skills_not_all_of_kens(tmp_path):
    """Every bot can use all of Ken's skills, but a bot's page shows only its own: a ready-made Reel editor shows video,
    a bot they made shows none and says it uses Ken's. Ken's page lists them all, with Remove. (A bot's page listed
    every one of Ken's skills as if they were the bot's: owner, 2026-12-09.)"""
    ken, chrome, close = await open_chat("normal", tmp_path)
    try:
        for name in ("video", "inbox"):
            skill = ken.engine.home / "skills" / name
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(f"---\nname: {name}\ndescription: The {name} skill\n---\nbody\n")
        reels, own = ken.engine.create_agent("Reel editor", skills=["video"]), ken.engine.create_agent("My bot")
        assert await chrome.until(f"{MESSAGES} >= 12", 10), "the chat didn't show"
        card = "[...document.querySelectorAll('.brain-card')].find((c) => c.querySelector('b')?.textContent === 'Skills')"
        rows = "[...document.querySelectorAll('.skill-row b')].map((b) => b.textContent).join(',')"
        for page, summary, listed, removable in ((f"#/p/{reels['id']}/brain", "video", "video", False),
                                                 (f"#/p/{own['id']}/brain", "Uses Ken’s skills", "", False),
                                                 ("#/brain", "inbox, video", "inbox,video", True)):
            await chrome.eval(f"location.hash = {json.dumps(page)}")
            assert await chrome.until(f"({card})?.querySelector('span').textContent === {json.dumps(summary)}", 10), f"wrong Skills line on {page}"
            await chrome.eval(f"({card}).click()")
            assert await chrome.until("!!document.querySelector('.np-help')", 5), f"the skills didn't open on {page}"
            assert await chrome.eval(rows) == listed, page
            assert await chrome.eval("[...document.querySelectorAll('.skill-row button')].some((b) => b.textContent === 'Remove')") is removable
            assert await chrome.eval("!!document.querySelector('.skills-more a[href=\"#/brain\"]')") is (not removable)  # a bot points to Ken's
        assert not chrome.errors, chrome.errors
    finally:
        await close()


async def test_a_big_photo_or_video_fits_the_library_viewer(tmp_path):
    """The Library's viewer shows the whole picture: one bigger than the window (a phone's 4K video, a 12 MP photo) is
    shrunk to fit between the top and the buttons. It was shown at its own size, so a tall video sat below the screen
    (owner, 2026-12-09). The page's real styles, with a tall and a wide picture."""
    import base64
    ken, chrome, close = await open_chat("normal", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10), "the chat didn't show"
        for width, height in ((2160, 3840), (4032, 1200)):
            picture = "data:image/png;base64," + base64.b64encode(png(width, height, 90)).decode()
            await chrome.eval(f"""(() => {{
              document.querySelector('.lib-viewer')?.remove();
              const v = document.createElement('div'); v.className = 'lib-viewer';
              v.innerHTML = '<div class="lib-v-media"><img alt=""></div><div class="lib-v-foot"><span class="lib-v-cap"><b>Video</b><small>Dec 8</small></span><span class="lib-v-acts"><button>Download</button></span></div>';
              v.querySelector('img').src = {json.dumps(picture)}; document.body.append(v); }})()""")
            assert await chrome.until("document.querySelector('.lib-viewer img').naturalWidth > 0", 10), "the picture didn't load"
            fits = await chrome.eval("""(() => { const r = (s) => document.querySelector(s).getBoundingClientRect();
              const p = r('.lib-viewer img'), m = r('.lib-v-media'), f = r('.lib-v-foot');
              return { ok: p.width > 50 && p.top >= m.top && p.bottom <= f.top + 1 && p.left >= 0 && p.right <= innerWidth + 1,
                       picture: [p.left, p.top, p.width, p.height].map(Math.round), buttonsAt: Math.round(f.top), window: [innerWidth, innerHeight] }; })()""")
            assert fits["ok"], f"a {width}x{height} picture doesn't fit the viewer: {fits}"
    finally:
        await close()


@pytest.fixture
def credits_accounts(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "KEN_CREDITS_FOR_NOW", "KEN_AUTO_CREDITS"):
        monkeypatch.setenv(name, "x")  # so whatever Ken sets is undone after the test
        monkeypatch.delenv(name)
    monkeypatch.setenv("KEN_INCLUDED_AI_URL", "https://credits.example/v1")
    monkeypatch.setenv("KEN_INCLUDED_AI_TOKEN", "included-key")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "their-own-token")
    monkeypatch.setenv("KEN_USE_CREDITS", "1")  # they picked Ken AI credits a while ago


async def test_settings_in_an_agent_shows_and_switches_home_ai(tmp_path, monkeypatch, credits_accounts):
    from web import use_ai

    monkeypatch.setenv("KEN_PLATFORM", "test")
    ken, chrome, close = await open_chat("credits", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10)
        agent = ken.engine.create_agent("Travel planning")
        await ken.engine.set_runtime(agent["id"], backend="codex", model="gpt-test")
        await chrome.eval(f"location.hash = '#/p/{agent['id']}'")
        assert await chrome.until("document.querySelector('.chat-top .model-select')?.selectedOptions[0]?.textContent === 'gpt-test'", 5)
        await use_ai(ken.engine, ken.app.setup, "claude")  # Home changed while the agent was open.
        await chrome.eval("document.querySelector('.side-settings').click()")
        active = "document.querySelector('.ai-name .ai-dot')?.parentElement.textContent"
        assert await chrome.until(f"{active} === 'Claude'", 5)
        await chrome.eval("""[...document.querySelectorAll('.ai-actions button')].find(b => b.textContent === 'Use my own ChatGPT').click()""")
        assert await chrome.until(f"{active} === 'ChatGPT'", 5)
        assert ken.engine.backend("home") == "codex"
        await chrome.eval("""[...document.querySelectorAll('.ai-actions button')].find(b => b.textContent === 'Use my own Claude').click()""")
        assert await chrome.until(f"{active} === 'Claude'", 5)
        assert ken.engine.backend("home") == "claude" and ken.engine.backend(agent["id"]) == "codex"
        assert not chrome.errors, chrome.errors
    finally:
        await close()


async def test_the_top_bar_says_which_ai_ken_is_on_and_switches(tmp_path, credits_accounts):
    """On Ken AI credits the top bar showed nothing at all, so people stayed on them for weeks after their own Claude
    was back (owner, 2026-12-10). It names the AI in use and switches to their own Claude and back, in one menu."""
    ken, chrome, close = await open_chat("credits", tmp_path)
    try:
        assert await chrome.until(f"{MESSAGES} >= 12", 10), "the chat didn't show"
        shown = "(() => { const s = document.querySelector('.chat-top .model-select'); return s ? s.selectedOptions[0]?.textContent : ''; })()"
        pick = "(() => {{ const s = document.querySelector('.chat-top .model-select'); s.value = JSON.stringify({}); s.dispatchEvent(new Event('change', {{ bubbles: true }})); return true; }})()"
        assert await chrome.until(f"{shown} === 'Ken AI credits'", 10), f"the top bar doesn't say Ken AI credits: {await chrome.eval(shown)!r}"
        groups = "[...document.querySelector('.chat-top .model-select').querySelectorAll('optgroup')].map((g) => g.label).join(',')"
        assert await chrome.eval(groups) == "Your Claude,Your ChatGPT,Ken AI credits"
        import base64
        if shot := os.environ.get("KEN_CHECK_SHOT"):
            Path(shot).write_bytes(base64.b64decode((await chrome.call("Page.captureScreenshot", format="png"))["data"]))
        await chrome.eval(pick.format('["claude", ""]'))
        assert await chrome.until(f"{shown} === 'Claude · Default'", 10), "it didn't switch to their own Claude"
        assert "KEN_USE_CREDITS" not in os.environ
        await chrome.eval(pick.format('["credits", ""]'))
        assert await chrome.until(f"{shown} === 'Ken AI credits'", 10), "it didn't switch back to Ken AI credits"
        assert os.environ.get("KEN_USE_CREDITS") == "1"
        # From credits to a ChatGPT model, then Claude: their own Claude, off credits (a plain Claude pick did nothing),
        # and while on ChatGPT the Claude group doesn't list the credits model as if it were theirs.
        await chrome.eval(pick.format('["codex", "gpt-test"]'))
        assert await chrome.until(f"{shown} === 'gpt-test'", 10), "it didn't switch to their ChatGPT"
        claude_models = "[...document.querySelector('.chat-top .model-select').querySelectorAll('optgroup[label=\"Your Claude\"] option')].map((o) => o.textContent).join(',')"
        assert await chrome.eval(claude_models) == "Claude · Default"
        await chrome.eval(pick.format('["claude", ""]'))
        assert await chrome.until(f"{shown} === 'Claude · Default'", 10), "from ChatGPT, Claude didn't switch to their own Claude"
        assert "KEN_USE_CREDITS" not in os.environ and ken.engine.backend("home") == "claude"
        # At phone width it stays in the top bar (not tucked into the chat's ⋯).
        await chrome.call("Emulation.setDeviceMetricsOverride", width=390, height=800, deviceScaleFactor=2, mobile=True)
        narrow = "(() => { const s = document.querySelector('.chat-top .top-ai .model-select'); return s && s.offsetParent ? s.selectedOptions[0]?.textContent : ''; })()"
        assert await chrome.until(f"{narrow} === 'Claude · Default'", 5), f"the top bar doesn't show the AI at phone width: {await chrome.eval(narrow)!r}"
        fits = "(() => { const t = document.querySelector('.chat-top'), s = document.querySelector('.top-ai .model-select').getBoundingClientRect(); return t.scrollWidth <= t.clientWidth && s.right <= innerWidth && s.width > 60; })()"
        assert await chrome.eval(fits), "the top bar doesn't fit at phone width"
        if shot := os.environ.get("KEN_CHECK_SHOT"):
            Path(shot.replace(".png", "-phone.png")).write_bytes(base64.b64decode((await chrome.call("Page.captureScreenshot", format="png"))["data"]))
        await chrome.call("Emulation.clearDeviceMetricsOverride")
        await sends_and_gets_a_reply(chrome)
        assert not chrome.errors, chrome.errors
        assert not await chrome.eval(ERROR_BAR)
    finally:
        await close()


async def test_browser_choice_in_settings(tmp_path, monkeypatch):
    import base64
    import connections

    ken, chrome, close = await open_chat("normal", tmp_path)
    try:
        monkeypatch.setattr(connections, "browser_installed", lambda key: key in ("chrome", "dia", "edge", "safari"))
        monkeypatch.setattr(connections, "browser_listening", lambda key: False)
        ken.app.connections = connections.Connections(tmp_path)
        assert await chrome.until(f"{MESSAGES} >= 12", 10)
        await chrome.eval("location.hash = '#/settings/tools'")
        picker = "document.querySelector('.browser-tool select')"
        assert await chrome.until(f"{picker}?.value === 'chrome'", 8)
        choice, page = ("dia", "dia://inspect") if sys.platform == "darwin" else ("edge", "edge://inspect")
        await chrome.eval(f"{{const s = {picker}; s.value = '{choice}'; s.dispatchEvent(new Event('change', {{bubbles:true}}));}}")
        assert await chrome.until(f"{picker}?.value === '{choice}' && !{picker}.disabled", 5)
        assert ken.app.connections.browser() == choice
        await chrome.call("Page.reload")
        assert await chrome.until(f"{picker}?.value === '{choice}'", 8)
        await chrome.eval("document.querySelector('.browser-tool button').click()")
        assert await chrome.until(f"document.body.innerText.includes('{page}/#remote-debugging')", 5)
        if shot := os.environ.get("KEN_BROWSER_SHOT"):
            Path(shot).write_bytes(base64.b64decode((await chrome.call("Page.captureScreenshot", format="png"))["data"]))
        if sys.platform == "darwin":
            await chrome.eval(f"{{const s = {picker}; s.value = 'safari'; s.dispatchEvent(new Event('change', {{bubbles:true}}));}}")
            assert await chrome.until(f"{picker}?.value === 'safari' && !{picker}.disabled", 5)
            await chrome.eval("document.querySelector('.browser-tool button').click()")
            assert await chrome.until("document.body.innerText.includes('Allow JavaScript from Apple Events')", 5)
            assert not await chrome.eval("document.body.innerText.includes('remote debugging')")
        assert not chrome.errors, chrome.errors
    finally:
        await close()
