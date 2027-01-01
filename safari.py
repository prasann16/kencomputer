"""Small signed-in Safari adapter for the browser MCP slot on macOS."""
from __future__ import annotations

import asyncio
import json
import secrets
from urllib.parse import urlsplit


ACCESS_HELP = ("Check Safari → Settings → Developer → Allow JavaScript from Apple Events "
               "and System Settings → Privacy & Security → Automation, then try again.")


def new_window(url: str) -> str:
    """Open the tagged URL directly. Never navigate whichever tab is current later."""
    return f"""
    set previousIDs to id of every window
    make new document with properties {{URL:{quoted(url)}}}
    set wid to id of front window
    if previousIDs contains wid then error "Safari did not create a new window"
    set w to window id wid
    if (count of tabs of w) is not 1 then error "Expected a new window"
    """


async def run_script(body: str) -> str:
    # Feed the script on stdin so form contents and URLs never appear in the process list.
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/osascript", "-", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(
            ('tell application "Safari"\n' + body + '\nend tell').encode()), 45)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        raise ValueError("Safari couldn't use this window. " + ACCESS_HELP)
    return out.decode().strip()


async def check_access() -> None:
    """Only on explicit Connect. No access to an existing page is needed for this test."""
    try:
        blank = "about:blank#ken-" + secrets.token_hex(16)
        result = await run_script(new_window(blank) + f"""
            set answer to ""
            repeat 20 times
                if exists (first tab of w whose URL is "{blank}") then exit repeat
                delay 0.1
            end repeat
            try
                set answer to do JavaScript "'ken-ready'" in (first tab of w whose URL is "{blank}")
            end try
            close (first tab of w whose URL is "{blank}")
            return answer
        """)
    except (OSError, asyncio.TimeoutError):
        raise ValueError("Safari didn't respond. " + ACCESS_HELP) from None
    if result != "ken-ready":
        raise ValueError(ACCESS_HELP)


def quoted(text: str) -> str:
    """An AppleScript text literal. Keep page JavaScript and AppleScript separate."""
    return json.dumps(text, ensure_ascii=False)


SNAPSHOT = """
const nodes = [...document.querySelectorAll(
  'a[href],button,input:not([type=hidden]),textarea,select,[role=button],[role=link],[contenteditable=true]'
)].filter(el => el.getClientRects().length).slice(0, 400);
window.__kenSnapshot = {token, nodes};
const controls = nodes.map((el, i) => {
  const name = el.getAttribute('aria-label') || el.labels?.[0]?.innerText || el.placeholder ||
    el.innerText || el.title || el.name || el.querySelector('img')?.alt || '';
  const state = {};
  if (el.matches('select')) {
    state.options = [...el.options].slice(0, 200).map(o => [o.value, o.label, o.disabled]);
  }
  if (el.matches('input[type=checkbox],input[type=radio]')) state.checked = el.checked;
  else if (el.matches('textarea,select,input:not([type=password]):not([type=file])')) state.value = el.value.slice(0, 200);
  return [token + '-' + i, el.getAttribute('role') || el.type || el.localName, name.trim().slice(0, 160), state];
});
return JSON.stringify({title: document.title, url: location.href,
  text: document.body?.innerText.slice(0, 30000), controls});
"""

ACTION = """
const node = window.__kenSnapshot?.token === token && window.__kenSnapshot.nodes[index];
if (!node?.isConnected) return 'Page changed. Take a new snapshot.';
if (node.disabled || node.readOnly) return 'Control unavailable.';
if (action === 'click') {
  const link = node.closest('a[href]');
  if (link && (link.origin !== location.origin || (link.target && link.target !== '_self'))) {
    if (!['https:', 'http:'].includes(link.protocol)) return 'Unsupported link. No click made.';
    return 'No click made. Open this link with new_page: ' + link.href;
  }
  node.click();
} else {
  if (node.isContentEditable) node.textContent = value;
  else if (node.matches('select')) {
    const options = [...node.options].filter(o => !o.matches(':disabled'));
    const matches = options.filter(o => o.value === value);
    const choices = matches.length ? matches : options.filter(o => o.label === value);
    if (choices.length !== 1 || node.multiple) return 'Choose one available option by value. No change made.';
    node.selectedIndex = choices[0].index;
  } else if (node.matches('textarea,input:not([type=file])')) {
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(node), 'value')?.set;
    if (!setter) return 'Cannot fill this control.';
    setter.call(node, value);
  } else return 'Cannot fill this control.';
  node.dispatchEvent(new Event('input', {bubbles:true}));
  node.dispatchEvent(new Event('change', {bubbles:true}));
}
return 'Done. Take a snapshot to verify.';
"""


def safari_server(connections):
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    server = MCPServer("Safari")
    # Safari exposes window IDs but no tab IDs. A replacement tab in the very
    # same window has a different browsing context. Never mark it on a retry.
    pages: dict[int, str] = {}

    async def execute(body: str, page_id: int | None = None) -> str:
        try:
            result = await run_script(body)
        except (ValueError, OSError, asyncio.TimeoutError):
            raise ToolError("Safari couldn't use this window. " + ACCESS_HELP) from None

        if result == "ken-tab-changed":
            if page_id is not None:
                pages.pop(page_id, None)
            raise ToolError("Safari's tab changed. Leave it alone and open a new page.")
        return result

    def require_access():
        data = connections.load()
        if data.get("browser") != "safari" or data.get("safari_connected") is not True:
            raise ToolError("Connect Safari in Settings → Tools → Browser first.")

    def window(page_id: int) -> str:
        require_access()
        if page_id not in pages:
            raise ToolError("Open a new page first.")
        return f"""
            set w to window id {page_id}
            if (count of tabs of w) is not 1 then return "ken-tab-changed"
        """

    @server.tool()
    async def new_page(url: str) -> str:
        """Open an HTTP(S) URL in a new Safari window. Use the returned page_id for snapshots and actions."""
        require_access()
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or not url.lower().startswith(("http://", "https://")):
            raise ToolError("Use an http or https website address.")
        marker = "ken-" + secrets.token_hex(16)
        # WebKit clears window.name on the first cross-origin navigation. Claim
        # only the document carrying this one-use fragment, never a same-site
        # replacement that happened to finish loading in the same window.
        base, _, fragment = url.partition("#")
        tag = "#ken-start-" + secrets.token_hex(16)
        restore = (f"location.replace({json.dumps('#' + fragment)})" if fragment else
                   "history.replaceState(history.state, '', location.href.split('#')[0])")
        mark = f"""(() => {{
            if (location.hash !== '{tag}' || !['https:', 'http:'].includes(location.protocol)) return false;
            window.name = '{marker}';
            {restore};
            return window.name;
        }})()"""
        page_id = int(await execute(new_window(base + tag) + f"""
            repeat 100 times
                if (count of tabs of w) is not 1 then return "ken-tab-changed"
                try
                    if (do JavaScript {quoted(mark)} in current tab of w) is "{marker}" then return wid
                end try
                delay 0.1
            end repeat
            return "ken-tab-changed"
        """))
        pages[page_id] = marker
        return f"Opened page_id {page_id}. Take a snapshot after the page loads."

    async def evaluate(page_id: int, code: str, *, closing: str = "") -> str:
        target = window(page_id)
        guard = f"if (window.name !== '{pages[page_id]}') return 'ken-tab-changed';"
        script = "(() => {" + guard + code + "})()"
        target += f"set outcome to do JavaScript {quoted(script)} in current tab of w\n"
        if closing:
            # Safari can refuse window.close() on a native window. Bind the
            # native close to the specific tab marked by the guarded script,
            # even if the user replaces it between these two Apple events.
            target += f"""
                if outcome is not "{closing}" then return "ken-tab-changed"
                repeat 10 times
                    if exists (first tab of w whose name is "{closing}") then exit repeat
                    delay 0.05
                end repeat
                close (first tab of w whose name is "{closing}")
            """
        return await execute(target + "return outcome", page_id)

    @server.tool()
    async def close_page(page_id: int) -> str:
        """Close the original Safari tab opened by Ken."""
        closing = "ken-close-" + secrets.token_hex(16)
        await evaluate(page_id, f"return document.title = '{closing}';", closing=closing)
        pages.pop(page_id, None)
        return "Closed."

    @server.tool()
    async def take_snapshot(page_id: int) -> str:
        """Read a page and its controls [uid, type, label, state]. Options are [value, label, disabled]. Retry if still loading."""
        return await evaluate(page_id, f'const token = "{secrets.token_hex(6)}";' + SNAPSHOT)

    async def act(page_id: int, uid: str, action: str, value: str = "") -> str:
        token, index = uid.rsplit("-", 1)
        args = json.dumps([token, int(index), action, value])
        return await evaluate(page_id, f"const [token,index,action,value] = {args};" + ACTION)

    @server.tool()
    async def click(page_id: int, uid: str) -> str:
        """Click a control from the latest snapshot of this page."""
        return await act(page_id, uid, "click")

    @server.tool()
    async def fill(page_id: int, uid: str, value: str) -> str:
        """Replace text in a field or choose a select value using the latest snapshot."""
        return await act(page_id, uid, "fill", value)

    return server
