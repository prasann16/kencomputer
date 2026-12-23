"""Small, literal-only OpenUI messages. Keep all data readable without a renderer.

The model can look up the catalog on demand. Accept a flat root and named rows only.
This lets the engine make a text transcript without running JS or interpreting expressions.
The client resolves the program with OpenUI using the same catalog.
"""
from __future__ import annotations

import json
import logging
import math
import re
from functools import lru_cache
from pathlib import Path

FENCE = "```ken-ui"
START = re.compile(r"(?m)^[ \t]*```ken-ui[ \t]*\r?$")
END = re.compile(r"(?m)^[ \t]*```[ \t]*\r?$")
ROOT = re.compile(r'root\s*=\s*Card\(\s*("(?:[^"\\]|\\.)*")\s*,\s*\[([a-zA-Z0-9_, ]+)\]\s*\)')
ITEM = re.compile(r"([a-z][a-zA-Z0-9_]{0,30})\s*=\s*([A-Z][a-zA-Z]+)\((.*)\)", re.DOTALL)
PATH = re.compile(r"(?<![\w/:.])(?:~|/)[^\s]*/[^\s]+\.[a-zA-Z0-9]+")  # a file on this computer, not a web address
WORDS = re.compile(r'"(?:[^"\\]|\\.)*"|(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])|[\])]')  # a card's strings, numbers and row ends
UNCLOSED = re.compile(r"\n[ \t]*\n(?![ \t]*[a-z]\w*\s*=)")  # no closing fence: the card stops where prose starts again
LIMIT = 12_000
log = logging.getLogger("ken")


@lru_cache(maxsize=1)
def catalog() -> dict[str, str]:
    return json.loads((Path(__file__).parent / "web/cards/catalog.json").read_text())


def guide() -> str:
    return """Use only when a visual or selection helps. Write a useful takeaway first (include the key answer
even if the card fails), then ONE final ken-ui fence in your reply. Example:
```ken-ui
root = Card("Thursday", [a,b])
a = Agenda([["9 am","Planning","Room 1"],["11 am","Lunch"]])
b = Choices([["Move lunch"],["Keep both"]])
```
One statement per line, up to 6 sections in root order, each with a JSON array of 1-40 rows. A single row keeps
both brackets: Callout([["Good to know","Shops close on Sunday"]]).
Keep the card under 12000 bytes, title up to 120 characters, cells up to 1200 (Draft/Notes body 6000).
Tables need 2-8 columns and a header. Use "" or null only for missing optional fields or table cells.
Only double-quoted strings or numbers. Columns below in order, ? optional. No code, actions, secrets,
private paths or unverified data. No approvals. Use numbers for charts, goals, ranges, budgets and splits.
Use the same unit throughout each chart. Local checks/sorts are temporary. Choices, MultiSelect, Availability,
Form and Range only fill an editable draft. Timer is a local countdown (1-86400 seconds, no alarm, disappears
on chat close). Use jobs for real reminders and give times in prose, too. Never request passwords or credentials.
Use specialized sections where useful, general ones only when they help. Plain text is fine.
""" + "\n".join(f"{name}: {fields}" for name, fields in catalog().items())


def visible(text: str) -> str:
    """Withhold a trailing marker even when it arrives one character at a time."""
    if "`" not in text:
        return text
    start = START.search(text)
    if start:
        return text[:start.start()].rstrip()
    line = text.rsplit("\n", 1)[-1].strip()
    if line and FENCE.startswith(line):
        return text.rpartition("\n")[0].rstrip()
    return text


def _cell(value, mask) -> str:
    if type(value) in (int, float) and math.isfinite(value) and abs(value) <= 1e15:
        return mask(str(value))
    if not isinstance(value, str) or not value.strip():
        raise ValueError
    value.encode("utf-8")  # reject unpaired surrogate escapes
    # Telegram's normal text handler can attach files named in a reply. Card
    # data must not accidentally hand over a local path.
    if PATH.search(value):
        raise ValueError
    return mask(value.strip())


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _rows(data: str) -> list:
    try:
        raw = json.loads(data)
        if isinstance(raw, str):  # Notes("One line")
            raw = [raw]
    except json.JSONDecodeError:
        # A trailing comma is common. Skip quoted strings, including escaped quotes.
        fixed = re.sub(r'"(?:[^"\\]|\\.)*"|,(?=\s*\])',
                       lambda m: "" if m[0] == "," else m[0], data)
        try:
            raw = json.loads(fixed)
        except json.JSONDecodeError:
            # One row written as plain arguments, or rows without their outer brackets: Callout("Good to know","...").
            raw = json.loads(f"[{fixed}]")
            if not any(isinstance(v, list) for v in raw):
                raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise ValueError
    return raw


def _program(source: str, mask) -> tuple[str, str]:
    # Separate safety from layout. Even if a card exceeds display limits, preserve
    # every readable row together as text. Bound recovery work on oversized input.
    size = len(source.encode())
    if size > 4 * LIMIT:
        raise ValueError
    lines = re.split(r"\n[ \t]*(?=[a-z]\w*\s*=)", source.strip())
    if not (root := ROOT.fullmatch(lines[0].strip())):
        raise ValueError
    title = _cell(json.loads(root[1]), mask)
    names = [name.strip() for name in root[2].split(",")]
    if len(set(names)) != len(names) or len(names) != len(lines) - 1:
        raise ValueError
    show = size <= LIMIT and len(names) <= 6 and len(title) <= 120
    plain = [title]
    program = [f'root = Card({json.dumps(title, ensure_ascii=False)}, [{",".join(names)}])']
    for name, line in zip(names, lines[1:]):
        item = ITEM.fullmatch(line.strip())
        if not item or item[1] != name or name in ("root", "true", "false", "null") or item[2] not in catalog():
            raise ValueError
        kind = item[2]
        raw = _rows(item[3])
        fields = catalog()[kind].split(",")
        low, high = sum(not f.endswith("?") for f in fields), len(fields)
        table = kind in ("Compare", "Table")
        if table:
            low = high = len(raw[0]) if isinstance(raw[0], list) else 0
            show &= len(raw) >= 2 and 2 <= high <= 8
        elif low == 1 and all(isinstance(v, str) for v in raw):
            raw = [[v] for v in raw]
        show &= len(raw) <= 40
        rows = []
        for row in raw:
            if not isinstance(row, list) or not row:
                raise ValueError
            # A missing last unit/alternative is an omitted argument. A middle
            # gap still needs a placeholder so the following fields stay aligned.
            while not table and len(row) > low and _blank(row[-1]):
                row.pop()
            cells = []
            valid = low <= len(row) <= high
            for i, value in enumerate(row):
                if _blank(value):
                    # Keep position for an absent middle column, e.g. task with owner but no due date.
                    valid &= table or i >= low
                    cells.append("—")
                else:
                    cell = _cell(value, mask)
                    show &= len(cell) <= (6000 if i == 1 and kind in ("Draft", "Notes") else 1200)
                    cells.append(cell)
            show &= valid
            rows.append(cells)
            if not valid:
                plain.append(" · ".join(cells))
            elif kind == "Quiz":
                plain.append(f"{cells[0]} — Answer: {cells[1]}")
            elif kind in ("Progress", "Habits", "Budget"):
                plain.append(f"{cells[0]} — {cells[1]} / {cells[2]} {' '.join(cells[3:])}".rstrip())
            elif kind == "Split":
                plain.append(f"{cells[0]} {cells[2]} ÷ {cells[1]} people")
            elif kind == "Timer":
                plain.append(f"{cells[0]} — {cells[1]} seconds")
            elif kind == "Form":
                plain.append(f"{cells[0]}?")
            elif kind == "Range":
                plain.append(f"{cells[0]} — choose {cells[1]}–{cells[2]} {' '.join(cells[3:])}".rstrip())
            else:
                plain.append(" · ".join(cells))
        program.append(f'{name} = {kind}({json.dumps(rows, ensure_ascii=False, separators=(",", ":"))})')
    return "\n".join(plain), "\n".join(program) if show else ""


def _plain(source: str, mask) -> str:
    """The words of a card that can't be shown: one line per row. A mistake in one section never costs them the answer."""
    lines, row = [], []
    for token in WORDS.findall(source):
        if token in "])":
            if row:
                lines.append(" · ".join(row))
            row = []
            continue
        try:
            value = str(json.loads(token)).strip()
            value.encode("utf-8")
        except (ValueError, UnicodeError):
            continue
        # The file's name, never its path (see _cell). Masked last, on exactly what is shown.
        value = mask(PATH.sub(lambda m: m[0].rsplit("/", 1)[1], value))
        if value:
            row.append(value)
    if row:
        lines.append(" · ".join(row))
    return "\n".join(lines)


def extract(text: str, mask) -> tuple[str, dict]:
    """Return one message. The first good card is drawn. Any other, and one that can't be read, stays as text in its
    place: nothing Ken wrote goes missing, and the raw program is never shown."""
    if FENCE not in text or not START.search(text):
        return text, {}
    parts, shown = [], None
    while start := START.search(text):
        parts.append(text[:start.start()].strip())
        rest = text[start.end():]
        end = END.search(rest) or UNCLOSED.search(rest)
        program, text = (rest[:end.start()], rest[end.end():]) if end else (rest, "")
        try:
            fallback, source = _program(program, mask)
        except (ValueError, RecursionError, OverflowError, OSError) as exc:
            log.info("Card shown as text: can't read it (%s)", type(exc).__name__)
            fallback, source = _plain(program, mask), ""
        if source and not shown:
            shown = fallback, source
        else:
            parts.append(fallback)
    parts.append(text.strip())
    if shown:
        parts.append(shown[0])  # last: the chat swaps these lines for the card
    body = "\n\n".join(filter(None, parts)) or "I couldn't display that card."
    return body, {"ui": {"v": 1, "source": shown[1], "lines": shown[0].count("\n") + 1}} if shown else {}
