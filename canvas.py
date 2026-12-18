"""Ken's canvas: a page Ken draws to show them something (how to make a thing, a diagram, an animation), live in their
chat on the web and phone, and as a picture on Telegram. Ken writes one self-contained HTML file and runs
`--canvas show <file> <title>`: the page is copied into Ken's canvas folder, so it shows wherever Ken saved it.

The page is only ever handed over as data and shown walled in (a sandboxed frame or web view, plus the rules below):
it can draw and animate, load libraries, fonts and pictures from the web, but it can't send anything anywhere, reach
their account or open other pages."""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024
ID_RE = re.compile(r"[0-9a-f]{16}")
RULES = ("default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' https:; style-src 'unsafe-inline' https:; "
         "img-src data: blob: https:; font-src data: https:; media-src data: blob: https:; connect-src 'none'; "
         "form-action 'none'; frame-src 'none'; base-uri 'none'")


# How the page is served on its own address (the web app's frame): walled in by the browser itself, so even opened
# directly it has no origin of its own, can't reach their account or send anything, and only Ken's app may frame it.
# The hosting site sets the same (ken-hosted proxy.ts, CANVAS_POLICY).
PAGE_POLICY = f"sandbox allow-scripts; {RULES}; frame-ancestors 'self'"


def folder(home: Path) -> Path:
    return home / "canvas"


# The page tells the chat how tall it is (a number, nothing else), so the chat sizes its frame to the drawing; when the
# chat has less room than that (a short window), it says how much, and the drawing shrinks to fit, all of it in view.
FIT = ("<script>(()=>{let fit=0;const tell=()=>{const d=document.documentElement,b=document.body;if(!b)return;"
       "d.style.zoom='';const h=Math.ceil(b.getBoundingClientRect().bottom+parseFloat(getComputedStyle(b).marginBottom||0));"
       "if(fit&&h>fit)d.style.zoom=String(fit/h);parent.postMessage({kenCanvasHeight:h},'*')};"
       "addEventListener('message',e=>{const f=e.data&&e.data.kenCanvasFit;if(e.source===parent&&f>0){fit=f;tell()}});"
       "new ResizeObserver(tell).observe(document.documentElement);addEventListener('load',tell)})()</script>")


def walled(page: str) -> str:
    """The page with its rules first, before anything in it (a page's own <head> can't come before them)."""
    page = re.sub(r"^﻿?\s*<!doctype[^>]*>", "", page, count=1, flags=re.I)
    return (f'<!DOCTYPE html><meta http-equiv="Content-Security-Policy" content="{RULES}">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">' + FIT + page)


def read(home: Path, cid: str) -> str:
    """One canvas, walled in. KeyError when there's no such canvas."""
    if not ID_RE.fullmatch(cid or ""):
        raise KeyError(cid)
    try:
        return walled((folder(home) / f"{cid}.html").read_text(errors="replace"))
    except OSError:
        raise KeyError(cid)


def show(home: Path, src: Path, title: str, chat: str) -> str:
    """Copy the page into the canvas folder and ask Ken's app to show it in the chat. Returns its id."""
    if not src.is_file():
        raise ValueError(f"There's no file at {src}.")
    if src.suffix.lower() not in (".html", ".htm"):
        raise ValueError("A canvas is one .html file.")
    if src.stat().st_size > MAX_BYTES:
        raise ValueError("That page is over 5 MB: make pictures smaller before putting them in.")
    cid = secrets.token_hex(8)
    folder(home).mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, folder(home) / f"{cid}.html")
    req = home / "requests" / f"{int(time.time() * 1000)}-canvas.json"
    req.parent.mkdir(parents=True, exist_ok=True)
    tmp = req.with_suffix(".tmp")
    tmp.write_text(json.dumps({"type": "canvas_show", "agent": chat, "id": cid, "title": " ".join(title.split())[:120]}))
    tmp.rename(req)
    return cid


def chromium() -> str | None:
    """A browser to take its picture with: Ken's own (a computer in the cloud has one)."""
    for c in (os.environ.get("KEN_CHROMIUM", ""), shutil.which("chromium") or "", shutil.which("chromium-browser") or ""):
        if c and Path(c).exists():
            return c
    return None


def picture(home: Path, cid: str, out: Path) -> bool:
    """A picture of the canvas, for Telegram (which can't show a page). False when there's no browser here."""
    browser = chromium()
    if not browser:
        return False
    width = 720  # as wide as it shows in the chat
    with tempfile.TemporaryDirectory(prefix="ken-canvas-") as tmp:
        page = Path(tmp) / "page.html"
        # Measured first, then taken at the drawing's own height: no empty space under it.
        page.write_text(read(home, cid) + "<script>addEventListener('load',()=>setTimeout(()=>{const b=document.body;"
                        "document.documentElement.setAttribute('data-ken-height',Math.ceil(b.getBoundingClientRect().bottom"
                        "+parseFloat(getComputedStyle(b).marginBottom||0)))},100))</script>")
        run = [browser, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={tmp}/profile",
               "--virtual-time-budget=2500"]
        try:
            dom = subprocess.run([*run, f"--window-size={width},900", "--dump-dom", page.as_uri()],
                                 capture_output=True, text=True, timeout=60).stdout
            tall = re.search(r'data-ken-height="(\d+)"', dom)
            height = min(max(int(tall.group(1)), 240), 2400) if tall else 900
            subprocess.run([*run, f"--window-size={width},{height}", f"--screenshot={out}", page.as_uri()],
                           capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return False
    return out.is_file() and out.stat().st_size > 0


def main(args: list[str], home: Path) -> int:
    if len(args) >= 2 and args[0] == "show":
        try:
            show(home, Path(args[1]).expanduser().resolve(), " ".join(args[2:]) or Path(args[1]).stem,
                 os.environ.get("KEN_CHAT", "home"))
        except ValueError as e:
            print(e)
            return 1
        print("It's showing in their chat now.")
        return 0
    print("usage: --canvas show <page.html> <title>", file=sys.stderr)
    return 2
