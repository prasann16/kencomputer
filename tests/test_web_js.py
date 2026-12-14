"""Ken's screens are plain JavaScript (no build step), so a typo anywhere in them is a blank page for everyone.
Every file must at least parse before it can ship (node --check, as the browser would read it)."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
@pytest.mark.parametrize("name", sorted(p.name for p in WEB.glob("*.js")))
def test_every_screen_script_parses(name, tmp_path):
    # app.js is loaded as a module; .mjs makes node parse it the same way
    copy = tmp_path / (name[:-3] + (".mjs" if name == "app.js" else ".js"))
    copy.write_text((WEB / name).read_text())
    r = subprocess.run(["node", "--check", str(copy)], capture_output=True, text=True)
    assert r.returncode == 0, f"web/{name} doesn't parse:\n{r.stderr[-800:]}"


def test_an_open_tab_cant_wait_forever_for_a_reply():
    # Ken in the cloud: a tab skips the 5-minute hang-up while Ken is answering in it. A "done" that never arrives
    # (the line dropped, Ken restarted mid-reply) must not keep the computer awake for as long as the tab stays open.
    js = (WEB / "app.js").read_text()
    assert "busy.clear()" in js.split("ws.onclose = () =>", 1)[1].split("\n", 1)[0]  # the line drops: forget it
    assert "REPLY_MS = 10 * 60000" in js and "!answering() && Date.now() - lastTouch > IDLE_MS" in js  # and after 10 min


def test_sign_out_and_delete_come_even_if_settings_opened_before_ken_answered():
    # Settings can open before /api/meta says Ken is in the cloud (a reload on #/settings, Ken waking). Asking who's
    # signed in only at opening left Sign out and Delete account missing: it must ask again once meta.hosted arrives.
    js = (WEB / "app.js").read_text()
    line = next(l for l in js.splitlines() if "/account/me.json" in l)
    assert "if (meta.hosted)" in line and line.rstrip().endswith("}, [meta.hosted]);")


def test_new_agent_ideas_fit_each_welcome_profile():
    # Hosted: the New agent screen shows only the ideas that suit what they said they do in the welcome. Each profile
    # needs five or it falls back to everything, and a typo in a tag would quietly hide an idea from that profile.
    js = (WEB / "app.js").read_text()
    block = js.split("const AGENT_IDEAS = [\n", 1)[1].split("\n];", 1)[0]
    tags = [re.search(r'", "([a-z ]+)"\],$', line).group(1).split() for line in block.splitlines()]
    assert len(tags) >= 25
    for profile in ("founder", "creator", "freelancer", "job", "student"):
        assert sum(profile in t for t in tags) >= 5, profile
    assert {p for t in tags for p in t} == {"founder", "creator", "freelancer", "job", "student"}


def test_a_chat_left_open_gets_fresh_photo_links():
    # Library photo links run out after a day. A chat left open overnight showed only the words, no photo, even on
    # new replies: the tab kept the old links. A picture that won't load (or the tab coming back) must fetch fresh ones.
    js = (WEB / "app.js").read_text()
    photos = js.split("function LibraryPhotos(", 1)[1].split("\nfunction ", 1)[0]
    assert "onError=${refreshLibrary}" in photos
    refresh = js.split("function refreshLibrary()", 1)[1].split("\n}", 1)[0]
    assert "fetch(LIB + 'list'" in refresh and "indexLibrary(l)" in refresh and "< 60000) return" in refresh


def test_a_code_box_wraps_and_has_its_own_copy():
    # A post Ken put in a code box couldn't be copied on a phone (one long line scrolling sideways). The box wraps
    # and its Copy button takes only what's inside, whatever Ken writes in it.
    js = (WEB / "app.js").read_text()
    md = js.split("function md(text)", 1)[1].split("\n}", 1)[0]
    assert "<${CodeBox} code=" in md
    box = js.split("function CodeBox(", 1)[1].split("\n}", 1)[0]
    assert "navigator.clipboard.writeText(code)" in box
    css = (WEB / "style.css").read_text()
    pre = next(l for l in css.splitlines() if l.startswith(".txt pre {"))
    assert "white-space: pre-wrap" in pre and "overflow-x: auto" not in pre


def test_a_bar_over_the_chat_until_their_apps_are_moved_and_reconnected():
    # Still on Agent37's apps, or apps to reconnect after the move: a bar over the chat (the site says which: its
    # /account/apps/status.json) that opens Settings → Apps, with Later for the day. Asked again on coming back.
    js = (WEB / "app.js").read_text()
    assert "fetch('/account/apps/status.json'" in js and "addEventListener('visibilitychange', back)" in js
    bar = js.split('${appsNote && !appsLater && html`<div class="apps-bar"', 1)[1].split("</div>`}", 1)[0]
    assert "openSettings('apps')" in bar and "'Update apps'" in bar and "'Reconnect'" in bar and "apps-bar-later" in bar


def test_settings_shows_the_apps_bar_too_except_on_the_apps_tab():
    js = (WEB / "app.js").read_text()
    assert "current !== 'apps' && html`<${AppsNote}" in js
    note = js.split("function AppsNote(", 1)[1].split("\n}", 1)[0]
    assert "fetch('/account/apps/status.json'" in note and "onClick=${onGo}" in note


def test_a_chats_menu_is_never_inside_the_scrolling_list():
    # The sidebar's ⋯ menu was drawn inside its row, in the scrolling list of chats: the list cut it off at the
    # sidebar's edge and the chat was painted over it, so pressing ⋯ showed only a shadow. The sidebar draws it now,
    # after the list, and no row is raised above the page for it.
    js = (WEB / "app.js").read_text()
    side = js.split("function ChatList(", 1)[1].split("\n}", 1)[0]
    rows, after = side.split('<nav class="chat-rows">', 1)[1].split("</nav>", 1)
    assert "pop-menu" not in rows and 'class="pop-menu side-menu"' in after
    css = (WEB / "style.css").read_text()
    assert ":has(.pop-menu)" not in css and ".row-more.open" in css


def test_a_chats_menu_stays_open_while_ken_replies():
    # The menu closed on any scroll anywhere on the page. The chat scrolls by itself while Ken replies (and when a
    # message or picture comes in), so pressing ⋯ then did nothing. It closes when its own list scrolls.
    js = (WEB / "app.js").read_text()
    side = js.split("function ChatList(", 1)[1].split("\n}", 1)[0]
    assert "rows?.addEventListener('scroll', close)" in side
    assert "addEventListener('scroll', close, true)" not in js
