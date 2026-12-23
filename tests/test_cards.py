"""One reply across chat, history, Telegram and the model's next session."""
import json

import pytest

import cards
from engine import HOME, Engine
from test_engine import FakeBrain, FakeSession
from test_hosted import signed_in


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path, FakeBrain())
    e.configure_home(tmp_path / "work", lambda: "Ken")
    return e


def message(source):
    return f"Two open slots.\n\n```ken-ui\n{source}\n```"


SOURCE = 'root = Card("Thursday", [a,b])\na = Agenda([["9 am","Planning"],["11 am","Lunch"]])\nb = Choices([["Move lunch"],["Keep both"]])'
REPLY = message(SOURCE)


def test_card_catalog_and_example():
    guide = cards.guide()
    example = guide[guide.index(cards.FENCE):].split("\n```", 1)[0] + "\n```"
    assert cards.extract(example, str)[1]["ui"]["v"] == 1
    assert all(f"{name}:" in guide for name in cards.catalog())


@pytest.mark.parametrize("source", [
    SOURCE.replace('Planning', '/tmp/report.pdf'), SOURCE.replace('Planning', '~/work/report.txt'),
    SOURCE.replace(',b]', ',c]'), SOURCE.replace('a,b]', 'a,a]'), SOURCE.replace('a,b]', 'a]'),
    SOURCE.replace('Agenda', 'Approve'), SOURCE.replace('Agenda', 'Mutation'),
    SOURCE.replace('["9 am","Planning"]', '["@Run",{}]'),
    SOURCE.replace('"Planning"', 'Query("list")'), SOURCE.replace('"Planning"', '"\\ud800"'),
    SOURCE.replace('Planning', 'a' * 48001),
    SOURCE.replace('"Planning"', '1e1000'), SOURCE + '\nx = Mutation("write")',
])
def test_a_bad_card_is_never_drawn_but_its_words_stay(source):
    text, extra = cards.extract(message(source), str)
    assert extra == {} and text.startswith("Two open slots.")
    assert "Lunch" in text and "Keep both" in text
    assert "root =" not in text and "[" not in text and "/tmp" not in text and "~/" not in text


def test_a_single_row_without_brackets_is_still_a_card():
    # What Haiku really wrote (2026-12-23): the last section cost them their whole 3-day trip plan.
    source = ('root = Card("Lisbon", [a,b])\na = Itinerary([["Day 1","Alfama"],["Day 2","Belém"]])\n'
              'b = Callout("Good to know","Lisbon is hilly, so (wear) good shoes.")')
    text, extra = cards.extract(message(source), str)
    assert "Belém" in text and extra["ui"]["source"].endswith('b = Callout([["Good to know","Lisbon is hilly, so (wear) good shoes."]])')


def test_every_card_in_a_reply_is_kept():
    second = SOURCE.replace("Thursday", "Friday").replace("Planning", "Review")
    text, extra = cards.extract(f"{REPLY}\n\nAnd Friday:\n\n```ken-ui\n{second}\n```\n\nTell me which.", str)
    assert extra["ui"]["source"] == SOURCE
    assert all(w in text for w in ("Two open slots.", "And Friday:", "Review", "Tell me which.")) and "```" not in text
    assert text.splitlines()[-extra["ui"]["lines"]:][0] == "Thursday"  # the lines the chat swaps for the card
    # a broken first card doesn't stop the second
    text, extra = cards.extract(REPLY.replace("Agenda", "Nope") + f"\n\n```ken-ui\n{second}\n```", str)
    assert "Planning" in text and extra["ui"]["source"] == second


def test_prose_after_an_unclosed_card_stays():
    text, _ = cards.extract(REPLY[:-4] + "\n\nTell me which suits you.", str)
    assert "Planning" in text and "Tell me which suits you." in text


def test_a_bad_card_masks_keys(engine):
    engine.set_key(HOME, "API_KEY", 'secret"value')
    text, extra = engine._reply(HOME, REPLY.replace("Planning", 'secret\\"value').replace("Agenda", "Nope"))
    assert extra == {} and "secret" not in text and "••••••" in text


def test_no_syntax_in_deltas_or_truncated_replies():
    for i in range(len(REPLY) + 1):
        assert cards.visible(REPLY[:i]).strip() in ("", "Two open slots.") or i < len("Two open slots.")
    cut = cards.extract(REPLY[:-1], str)[0]
    assert "Planning" in cut and "root =" not in cut and "`" not in cut
    text, extra = cards.extract(REPLY + "\nMore prose.", str)
    assert "More prose." in text and "Planning" in text and extra["ui"]["source"] == SOURCE
    code = "Example\n```python\nprint(7)\n```"
    assert cards.extract(code, str) == (code, {})


def test_card_masks_escaped_keys(engine):
    engine.set_key(HOME, "API_KEY", 'secret"value')
    text, extra = engine._reply(HOME, REPLY.replace("Planning", 'secret\\"value'))
    assert "secret" not in text + json.dumps(extra)
    assert '••••••' in text and '••••••' in extra["ui"]["source"]


@pytest.mark.parametrize("scheduled", [False, True])
async def test_one_reply_on_every_surface(engine, monkeypatch, scheduled):
    async def ask(self, prompt, on_text, on_tool=None, on_delta=None):
        if on_delta:
            for t in ("Two open", REPLY[:22], REPLY[:-4], REPLY):
                await on_delta(t)
        await on_text(REPLY)
        return REPLY
    monkeypatch.setattr(FakeSession, "ask", ask)
    history, sent = [], []
    engine.history_hook = lambda role, text: history.append((role, text))
    events = engine.subscribe()

    async def deliver(t):
        sent.append(t)
    if scheduled:
        await engine.run_job(HOME, "Brief me", job={"label": "Brief"}, listener=deliver)
    else:
        await engine.send_message(HOME, "Schedule?", via="telegram", listener=deliver)
    replies = [m for m in engine.messages(HOME) if m["role"] == "ken"]
    assert len(replies) == len(sent) == 1
    msg = replies[0]
    assert msg["ui"]["source"] == SOURCE
    assert history[-1] == ("ken", msg["text"]) and sent == [msg["text"]]
    assert "Planning" in sent[0] and "Keep both" in sent[0] and "root =" not in sent[0]
    deltas = []
    while not events.empty():
        event = events.get_nowait()
        if event["type"] == "chat.delta":
            deltas.append(event["text"])
    assert deltas == ([] if scheduled else ["Two open", "Two open slots."])
    if scheduled:
        assert "root =" not in engine.kv_get("jobs:said:home")


async def test_cards_served_locally(engine, aiohttp_client):
    _, client = await signed_in(engine, aiohttp_client)
    for path in ("cards/view.js", "cards/sort.js", "cards/parser.js", "cards/catalog.json", "cards/style.css", "cards/icons.svg", "vendor/openui.js"):
        assert (await client.get("/" + path)).status == 200


@pytest.mark.parametrize("kind, rows, expected", [
    ("Tasks", '[["Pay rent",null,"Me"]]', "Me"),
    ("Tasks", '[["Pay rent","","Me"]]', "Me"),
    ("Compare", '[["","Plan A","Plan B"],["Cost",null,"10"]]', "Plan B"),
    ("List", '["Milk", "Eggs"]', "Eggs"),
    ("List", '[\n["Milk,]"],\n["Eggs",],\n]', "Milk,]"),
    ("Draft", json.dumps([["Subject", "x" * 1300]]), "x" * 1300),
])
def test_common_formatting_still_renders(kind, rows, expected):
    text, extra = cards.extract(message(f'root = Card("Plan", [a])\na = {kind}({rows})'), str)
    assert expected in text and expected in extra["ui"]["source"]


@pytest.mark.parametrize("source", [
    SOURCE.replace('["9 am","Planning"]', '["9 am"]'),
    SOURCE.replace('Planning', 'a' * 12001),
    SOURCE.replace('Planning', 'a' * 1201),
    SOURCE.replace('Thursday', 'T' * 121),
    SOURCE.replace('Agenda', 'Table').replace('["11 am","Lunch"]', '["Lunch"]'),
    SOURCE.replace('["9 am","Planning"]', '["9 am","Planning"],' * 39 + '["9 am","Planning"]'),
])
def test_layout_limits_preserve_readable_rows(source):
    text, extra = cards.extract(message(source), str)
    assert extra == {}
    assert "9 am" in text and "Lunch" in text and "Keep both" in text and "root =" not in text


def test_only_trailing_optional_blanks_are_omitted():
    source = ('root = Card("Plan", [a,b,c,d,e])\n'
              'a = Bars([["A",10],["B",20,null]])\n'
              'b = Quiz([["Capital?","Lima","Quito",""]])\n'
              'c = Tasks([["Rent",null,"Sam"]])\n'
              'd = Compare([["A","B"],["X",null]])\n'
              'e = Range([["Guests",1,10,""]])')
    _, extra = cards.extract(message(source), str)
    assert extra["ui"]["source"].splitlines()[1:] == [
        'a = Bars([["A","10"],["B","20"]])',
        'b = Quiz([["Capital?","Lima","Quito"]])',
        'c = Tasks([["Rent","—","Sam"]])',
        'd = Compare([["A","B"],["X","—"]])',
        'e = Range([["Guests","1","10"]])',
    ]
