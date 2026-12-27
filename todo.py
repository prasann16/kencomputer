"""The person's own to-do list: one Markdown file, todo.md, beside SOUL.md in Ken's workspace.

    ## Open
    - [ ] Call the dentist (added Dec 27)

    ## Done
    - [x] Book flights (added Dec 20, done Dec 27)

The file is the source of truth. Ken edits it in the chat ("add X", "done X"), the app's Tasks card edits the same
file through here, and a person may open it in any editor. So nothing here rewrites the file: a change touches the one
line it is about and leaves every other line (a first line saying what the list is, notes, other headings, blank
lines) exactly as it was. Everything in this module works on text; the engine reads and writes the file.
"""

from __future__ import annotations

import hashlib
import re
import time

FILE = "todo.md"
TEXT_MAX = 500  # characters of one to-do
FILE_MAX = 200_000  # characters of the whole file; a longer one is not opened or written from the app
SHOWN_MAX = 500  # to-dos sent to the screen of each kind (open, done)

_ITEM = re.compile(r"^(\s*)([-*+]) \[([ xX])\]\s+(.*?)\s*$")
_HEAD = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)[\s#]*$")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_DAY = r"(?:%s)[a-z]* \d{1,2}(?:,? \d{4})?" % "|".join(_MONTHS)
# The bracket at the end of a line that says when: "(added Dec 27)", "(Dec 27)", "(added Dec 20, done Dec 27)".
_NOTE = re.compile(r"\s*\(((?:added |done )?%s[^()]*)\)$" % _DAY)
_DONE_PART = re.compile(r"(?:^|[,;]\s*)done %s" % _DAY)


def day(now: float | None = None) -> str:
    """Today as the list writes it: "Dec 27". (Not strftime's %b, which follows the computer's language.)"""
    t = time.localtime(now)
    return f"{_MONTHS[t.tm_mon - 1]} {t.tm_mday}"


def clean(text: str) -> str:
    """What they typed, as one line of the list. Raises ValueError when there is nothing, or too much."""
    text = " ".join(str(text).split())
    text = re.sub(r"^[-*+]\s+(\[[ xX]\]\s*)?", "", text).strip()  # they pasted a list line
    if not text:
        raise ValueError("Write what there is to do first.")
    if len(text) > TEXT_MAX:
        raise ValueError(f"That is too long for one to-do: keep it under {TEXT_MAX} characters.")
    return text


def _split(rest: str) -> tuple[str, str]:
    """A line's words and its when-note: "Call the dentist (added Dec 27)" -> ("Call the dentist", "added Dec 27")."""
    m = _NOTE.search(rest)
    if m and rest[:m.start()].strip():
        return rest[:m.start()].strip(), m.group(1).strip()
    return rest, ""


def parse(text: str) -> list[dict]:
    """Every to-do in the file, in the file's order: {id, text, note, done, line}. A to-do is any checkbox line; a
    ticked one is done whichever heading it sits under. `id` names a line by what it says (and which one, when two
    say the same), so it still finds the line after the file changed around it."""
    items, seen = [], {}
    for i, line in enumerate(text.split("\n")):
        m = _ITEM.match(line)
        if not m or not m.group(4):
            continue
        rest = m.group(4)
        key = hashlib.sha1(rest.encode()).hexdigest()[:10]
        seen[key] = n = seen.get(key, 0) + 1
        words, note = _split(rest)
        items.append({"id": key if n == 1 else f"{key}-{n}", "text": words, "note": note, "done": m.group(3) != " ", "line": i})
    return items


def listing(text: str) -> dict:
    """For the screen: open to-dos in the file's order, done ones as the file has them (newest first when Ken or the
    app ticked them)."""
    items = [{k: v for k, v in it.items() if k != "line"} for it in parse(text)]
    is_open, done = [it for it in items if not it["done"]], [it for it in items if it["done"]]
    return {"open": is_open[:SHOWN_MAX], "done": done[:SHOWN_MAX], "open_count": len(is_open), "done_count": len(done)}


def open_lines(text: str, limit: int = 0) -> list[str]:
    """The open to-dos as plain lines (the words only), for a phone message. `limit`: at most this many."""
    words = [it["text"] for it in parse(text) if not it["done"]]
    return words[:limit] if limit else words


# ------------------------------------------------------------------ changes (text in, text out)

def _section(lines: list[str], name: str) -> tuple[int, int] | None:
    """(line of the heading, line after its last line) for the '## Open' or '## Done' section, or None."""
    start = next((i for i, ln in enumerate(lines) if (h := _HEAD.match(ln)) and h.group(1).strip().lower().startswith(name)), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if _HEAD.match(lines[i])), len(lines))
    return start, end


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _block(lines: list[str], i: int) -> int:
    """Lines a to-do owns: itself and any indented lines right under it (a note, sub-points). Returns the count."""
    n = 1
    while i + n < len(lines) and lines[i + n].strip() and _indent(lines[i + n]) > _indent(lines[i]):
        n += 1
    return n


def _open_slot(lines: list[str]) -> int:
    """Where a new open to-do goes: under the last one in '## Open'. Makes the heading when the file has none."""
    sec = _section(lines, "open")
    if sec is None:
        done = _section(lines, "done")
        if done:  # a Done heading only: Open goes above it
            lines[done[0]:done[0]] = ["## Open", ""]
            return done[0] + 1
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ([""] if lines else ["# To-do", ""]) + ["## Open"]
        return len(lines)
    start, end = sec
    last = start
    for i in range(start + 1, end):
        if _ITEM.match(lines[i]):
            last = i + _block(lines, i) - 1
    return last + 1


def _done_slot(lines: list[str]) -> int:
    """Where a just-ticked to-do goes: first under '## Done', so the newest is on top."""
    sec = _section(lines, "done")
    if sec is None:
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ["", "## Done"]
        return len(lines)
    return sec[0] + 1


def _find(text: str, item_id: str) -> tuple[list[str], dict]:
    item = next((it for it in parse(text) if it["id"] == item_id), None)
    if item is None:
        raise KeyError(item_id)
    return text.split("\n"), item


def _finish(lines: list[str]) -> str:
    return "\n".join(lines).rstrip("\n") + "\n"


def _compose(lines: list[str], item: dict, mark: str, words: str, note: str) -> str:
    m = _ITEM.match(lines[item["line"]])
    return f"{m.group(1)}{m.group(2)} [{mark}] {words}" + (f" ({note})" if note else "")


def add(text: str, what: str, today: str | None = None) -> str:
    lines = text.split("\n") if text.strip() else []
    at = _open_slot(lines)
    lines.insert(at, f"- [ ] {clean(what)} (added {today or day()})")
    if at + 1 < len(lines) and _HEAD.match(lines[at + 1]):
        lines.insert(at + 1, "")  # keep a blank line before the next heading
    return _finish(lines)


def tick(text: str, item_id: str, done: bool = True, today: str | None = None) -> str:
    """Done: the line moves to the top of '## Done' with today's date. Not done after all: back to the end of Open."""
    lines, item = _find(text, item_id)
    if item["done"] == done:
        return text
    words, note = item["text"], item["note"]
    if done:
        note = f"{note}, done {today or day()}" if note else f"done {today or day()}"
    else:
        note = _DONE_PART.sub("", note).strip(" ,;")
    i = item["line"]
    block = lines[i:i + _block(lines, i)]
    block[0] = _compose(lines, item, "x" if done else " ", words, note)
    del lines[i:i + len(block)]
    at = _done_slot(lines) if done else _open_slot(lines)
    lines[at:at] = block
    if at + len(block) < len(lines) and _HEAD.match(lines[at + len(block)]):
        lines.insert(at + len(block), "")
    return _finish(lines)


def edit(text: str, item_id: str, what: str) -> str:
    """New words for one to-do. Its place, its tick and its when-note stay."""
    lines, item = _find(text, item_id)
    lines[item["line"]] = _compose(lines, item, "x" if item["done"] else " ", clean(what), item["note"])
    return _finish(lines)


def remove(text: str, item_id: str) -> str:
    lines, item = _find(text, item_id)
    i = item["line"]
    del lines[i:i + _block(lines, i)]
    return _finish(lines)
