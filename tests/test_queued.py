"""A message sent while Ken is busy shows as Queued on their screens until Ken has read it, with Send now: Ken stops the
step it's on and reads it. (Stop is different: it ends the work, and a message waiting in it goes unanswered.)"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine import HOME  # noqa: E402
from test_auto_credits import ken  # noqa: E402,F401
from test_switch_by_asking import accounts  # noqa: E402
from web import WebApp  # noqa: E402

WEB = Path(__file__).resolve().parent.parent / "web"


class Working:
    """The chat, in the middle of a long piece of work."""
    busy = True

    def __init__(self):
        self.taken, self.hurried = [], 0

    async def steer(self, prompt, taken=None):
        self.taken.append(taken)
        return True

    async def read_now(self):
        self.hurried += 1
        return True


async def test_the_app_marks_a_message_queued_and_send_now_reaches_ken(ken, aiohttp_client):  # noqa: F811
    app = WebApp(ken, ken.home, setup=accounts(ken))
    client = await aiohttp_client(app.build())
    await client.get(f"/login?token={app.token}", allow_redirects=False)
    assert (await (await client.get("/api/chats/home")).json())["queued"] == []
    assert (await (await client.post("/api/chats/home/now", json={})).json()) == {"sent": False}  # nothing waits

    work = Working()
    ken.chats[HOME] = work
    lock = ken.chat_locks.setdefault(HOME, asyncio.Lock())
    await lock.acquire()

    async def about_the_work(*a, **k):
        return False
    ken._reply_aside = about_the_work
    try:
        sent = (await (await client.post("/api/chats/home/messages", json={"text": "make it blue"})).json())["message"]
        for _ in range(50):
            if work.taken:
                break
            await asyncio.sleep(0.01)
        assert (await (await client.get("/api/chats/home")).json())["queued"] == [sent["id"]]
        assert (await (await client.post("/api/chats/home/now", json={})).json()) == {"sent": True} and work.hurried == 1
        work.taken[0]()  # Ken has read it
        assert (await (await client.get("/api/chats/home")).json())["queued"] == []
    finally:
        lock.release()


def test_the_chat_shows_queued_with_send_now_only_when_ken_says_so():
    # The screens come from the site and reach people before their Ken updates: a Ken that says nothing about what
    # waits must show no label and no button.
    js = (WEB / "app.js").read_text()
    assert "const queued = (chat && chat.queued) || []" in js
    line = next(l for l in js.splitlines() if "queued.includes(m.id)" in l)
    assert "'Queued'" in line and "Send now" in line and "m.id === lastQueued" in line
    assert "if (ev.type === 'chat.queued')" in js and "/now`, { json: {} }" in js
