"""Ken's reels. A talking video is cut once with ffmpeg at the voice's real edges; then Remotion draws only
what has to look designed (each look of the captions, once, and the graphics for the seconds they're on screen)
and ffmpeg lays it over the footage with the framing, push-ins and grain in one pass. Everything drawn is kept by
what's in it, so a fix redraws only what changed. Remotion is set up the first time it's needed, never bundled:
its own Node, the kit's packages and the Chrome it draws with, all in <home>/tools (about 750 MB).

    ken --video-cut <folder>                     the numbered transcript of <folder>/source.*, to pick what to keep
    ken --video-cut <folder> 0-40,45-80 [--speed 1.1] [--no-zoom] [--x 0.3]
                                                 cut to those words, in the order said (or `all`): cut.mp4 and props.json
    ken --video-colors <folder>                  the colours in the footage (most present first) and a light and a dark from the room
    ken --video-stills <folder> 1.5 9 24         a few frames of the reel, side by side in checks/sheet.jpg
    ken --video-render <folder> [--plan]      reel-vN.mp4 (reel.mp4 is the newest); a change redraws only what it changed (--plan: how much it would draw)
    ken --video-captions <folder> [--out x.mp4]  captioned.mp4: cut.mp4 with its words burned in by ffmpeg, minutes
                                                 instead of an hour for a long video (captions only, no graphics)
    ken --video-setup                            set up Remotion now (safe to repeat)
"""
from __future__ import annotations

import hashlib
import json
import re
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

import video

NODE_VERSION = "22.20.0"
NODE_SHA256 = {  # from https://nodejs.org/dist/v22.20.0/SHASUMS256.txt
    "darwin-arm64": "cc04a76a09f79290194c0646f48fec40354d88969bec467789a5d55dd097f949",
    "darwin-x64": "00df9c5df3e4ec6848c26b70fb47bf96492f342f4bed6b17f12d99b3a45eeecc",
    "linux-arm64": "4181609e03dcb9880e7e5bf956061ecc0503c77a480c6631d868cb1f65a2c7dd",
    "linux-x64": "eeaccb0378b79406f2208e8b37a62479c70595e20be6b659125eb77dd1ab2a29",
}
SOURCE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "video" / "kit"


def node_dir(home: Path) -> Path:
    return home / "tools" / "node"


def kit_dir(home: Path) -> Path:
    # A machine built with the kit already installed (Ken's cloud computers) says where with KEN_VIDEO_KIT.
    return Path(os.environ["KEN_VIDEO_KIT"]) if os.environ.get("KEN_VIDEO_KIT") else home / "tools" / "remotion-kit"


def ready(home: Path) -> bool:
    if os.environ.get("KEN_VIDEO_KIT"):
        return (kit_dir(home) / "node_modules").is_dir()
    stamp = kit_dir(home) / ".ready"
    return stamp.exists() and stamp.read_text() == _kit_version()


def _kit_version() -> str:
    return hashlib.sha256((SOURCE / "package-lock.json").read_bytes()).hexdigest()[:16]


def _platform() -> str:
    system = {"Darwin": "darwin", "Linux": "linux"}.get(platform.system())
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64", "AMD64": "x64"}.get(platform.machine())
    if not system or not arch:
        raise SystemExit(f"Video tools aren't available on {platform.system()} {platform.machine()} yet.")
    return f"{system}-{arch}"


def _env(home: Path) -> dict:
    return {**os.environ, "PATH": f"{node_dir(home) / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
            "npm_config_update_notifier": "false", "npm_config_fund": "false", "npm_config_audit": "false"}


def _download(url: str, dest: Path, say) -> None:
    with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
        total, done, shown = int(r.headers.get("Content-Length") or 0), 0, -1
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            pct = done * 100 // total if total else 0
            if pct // 25 != shown:
                shown = pct // 25
                say(f"  downloading Node… {pct}%")


def ensure_node(home: Path, say=print) -> Path:
    """Ken's own Node, so it never depends on (or changes) one they installed themselves."""
    node = node_dir(home) / "bin" / "node"
    if node.exists():
        return node
    plat = _platform()
    name = f"node-v{NODE_VERSION}-{plat}"
    node_dir(home).parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=node_dir(home).parent) as tmp:
        archive = Path(tmp) / f"{name}.tar.gz"
        _download(f"https://nodejs.org/dist/v{NODE_VERSION}/{name}.tar.gz", archive, say)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != NODE_SHA256[plat]:
            raise SystemExit("The Node download didn't match its checksum, so it wasn't installed. Try again later.")
        with tarfile.open(archive) as t:
            t.extractall(tmp, filter="data")
        shutil.rmtree(node_dir(home), ignore_errors=True)
        (Path(tmp) / name).rename(node_dir(home))
    return node


def setup(home: Path, say=print) -> Path:
    """Node, the kit's packages and Remotion's Chrome. Each step is skipped when it's already done."""
    if ready(home):
        say(f"Video tools are ready: {kit_dir(home)}")
        return kit_dir(home)
    say("Setting up video tools (one time, a few minutes)…")
    ensure_node(home, say)
    kit = kit_dir(home)
    kit.mkdir(parents=True, exist_ok=True)
    for f in ("package.json", "package-lock.json"):
        shutil.copyfile(SOURCE / f, kit / f)
    npm = node_dir(home) / "bin" / "npm"
    say("  installing Remotion…")
    _run([str(npm), "ci", "--no-audit", "--no-fund", "--loglevel=error"], kit, home)
    say("  getting the browser Remotion renders with…")
    _run([str(node_dir(home) / "bin" / "npx"), "remotion", "browser", "ensure"], kit, home)
    (kit / ".ready").write_text(_kit_version())
    say(f"Video tools are ready: {kit}")
    return kit


def _run(cmd: list[str], cwd: Path, home: Path) -> None:
    r = subprocess.run(cmd, cwd=cwd, env=_env(home), capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"{' '.join(Path(c).name for c in cmd[:2])} failed:\n{(r.stderr or r.stdout)[-2000:]}")


ENGINE = ("compose.mjs", "lib.mjs", "plan.mjs", "render.mjs", "stills.mjs", "tsconfig.json", "sfx")


def _project(home: Path, folder: Path, say=print) -> None:
    """The reel's Remotion project in its folder, using the kit's packages. The renderers are always the current
    ones; src/ is the reel's own code (Ken may add a graphic there), so it's copied once and then left alone."""
    kit = setup(home, say)
    template = SOURCE / "template"
    src = folder / "src"
    if src.exists() and not (src / "graphics").exists():  # from the older video tools (cards only)
        old = folder / "src-old"
        shutil.rmtree(old, ignore_errors=True)
        src.rename(old)
    for item in template.iterdir():
        dest = folder / item.name
        if item.name == "src":
            # Ken's own files are kept; any of the kit's that went missing come back, so the reel always builds.
            for f in item.rglob("*"):
                to = dest / f.relative_to(item)
                if f.is_file() and not to.exists():
                    to.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(f, to)
        elif item.name in ENGINE:
            if dest.is_dir():
                shutil.rmtree(dest)
            (shutil.copytree if item.is_dir() else shutil.copyfile)(item, dest)
    modules = folder / "node_modules"
    if not os.path.lexists(modules):
        modules.symlink_to(kit / "node_modules", target_is_directory=True)
    # Remotion keeps its Chrome in node_modules/.remotion next to the nearest package.json. Without one here it
    # looked from the reel's own folder, found nothing and downloaded Chrome again (100 MB) for every reel.
    package = folder / "package.json"
    if not package.exists():
        package.write_text('{"private": true}\n')


# Cutting a talking video. Whisper's word times are rough (a word often "ends" before the voice
# does, or "starts" in the pause before it), so the edges come from the audio itself: each cut
# starts just before the voice does and ends after it fades, and a long pause inside what's kept
# is shortened, never removed, so the video keeps breathing.
HOP = 0.02              # loudness is measured every 20 ms
QUIET = 0.2             # this much quiet is the end of a phrase
LEAD, TAIL = 0.15, 0.3  # kept before the voice starts and after it stops
END_HOLD = 1.0          # after the reel's very last word, so the ending settles instead of clipping
PAUSE = 1.5             # quiet longer than this inside a kept part is shortened...
KEEP_PAUSE = 0.7        # ...to this (a natural breath, so it doesn't feel like a cut)
FADE_IN, FADE_OUT = 0.02, 0.03  # audio fades at each join, to avoid clicks
FPS = 30


def _source(folder: Path) -> Path:
    found = [p for p in folder.glob("source.*") if p.suffix.lower() not in (".json", ".srt", ".txt")]
    if not found:
        raise SystemExit(f"Copy the video into {folder} as source.<ext> and run transcribe_media on it first.")
    words = found[0].with_suffix(".words.json")
    if not words.exists():
        raise SystemExit(f"Run transcribe_media on {found[0]} first (it writes {words.name}).")
    return found[0]


def _loud(src: Path) -> list[bool]:
    """Where someone is talking, every 20 ms, judged against this video's own background noise."""
    import numpy as np

    # Only the voice's frequencies, so wind and traffic don't count as talking.
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000",
                          "-af", "highpass=f=150,lowpass=f=3500", "-f", "s16le", "-"], capture_output=True, check=True).stdout
    a = np.frombuffer(raw, np.int16).astype(np.float32) / 32768
    hop = int(16000 * HOP)
    n = len(a) // hop
    db = 20 * np.log10(np.sqrt((a[:n * hop].reshape(n, hop) ** 2).mean(1)) + 1e-5)
    floor, voice = np.percentile(db, 15), np.percentile(db, 90)
    loud = db > floor + 0.4 * (voice - floor)
    # Speech flickers between syllables: fill gaps under 100 ms, then drop blips under 60 ms.
    run = lambda x, k: np.convolve(x.astype(float), np.ones(k), "same")
    loud = run(run(loud, 5) > 0, 5) >= 5
    loud = run(run(loud, 3) >= 3, 3) > 0
    return [bool(x) for x in loud]


def _quiet_runs(loud: list[bool]) -> list[tuple[float, float]]:
    runs, start = [], None
    for i, on in enumerate(loud + [True]):
        if not on and start is None:
            start = i
        elif on and start is not None:
            if (i - start) * HOP >= QUIET:
                runs.append((start * HOP, i * HOP))
            start = None
    return runs


def _pieces(words: list[dict], keep: list[tuple[int, int]], quiet: list[tuple[float, float]], loud: list[bool],
            length: float) -> list[list]:
    """Source-time ranges to keep, [start, end, is a real cut]: whole phrases with soft edges, long pauses shortened."""
    out = []
    talking = lambda t: 0 <= int(t / HOP) < len(loud) and loud[int(t / HOP)]
    for a, b in keep:
        s, e = words[a]["s"], words[b]["e"]
        lo = words[a - 1]["e"] if a > 0 else 0.0           # never back into a word that's cut
        hi = words[b + 1]["s"] if b + 1 < len(words) else length
        # Start: just before the voice comes back after the quiet before the first word.
        before = [q for q in quiet if max(lo, s - 0.8) <= q[1] <= s + 0.15]
        start = max(lo, (before[-1][1] if before else s) - LEAD)
        # End: where the voice actually stops after the last word starts (Whisper often stretches a
        # word's end across the pause after it), plus a tail, but not into what comes next.
        after = [q for q in quiet if words[b]["s"] + 0.08 <= q[0] <= e + 0.8]
        tail = END_HOLD if (a, b) == keep[-1] else TAIL
        end = min(after[0][0] + tail, after[0][1] - 0.05) if after else max(e, min(e + tail, hi - 0.05))
        # If an edge still lands on the voice, slide it out into the quiet.
        for _ in range(25):
            if not talking(start) or start - HOP < lo + 0.02:
                break
            start -= HOP
        for _ in range(25):
            if not talking(end) or end + HOP > hi - 0.02:
                break
            end += HOP
        start, end = max(0.0, start), min(length, end)
        # Long pauses inside: keep a short breath of each side. Only the first piece of a range is a real cut.
        cur, first = start, True
        for q0, q1 in quiet:
            if q0 > cur + 0.1 and q1 < end - 0.1 and q1 - q0 > PAUSE:
                out.append([cur, q0 + KEEP_PAUSE / 2, first])
                cur, first = q1 - KEEP_PAUSE / 2, False
        out.append([cur, end, first])
    merged = []
    for p in out:  # in play order; only neighbours that touch in the source merge
        if merged and 0 <= p[0] - merged[-1][1] < 0.12:
            merged[-1][1] = max(merged[-1][1], p[1])
        else:
            merged.append(p)
    # A part that's only quiet (Whisper put a word in a pause) isn't worth a cut.
    silent = lambda a, b: any(q0 <= a + 0.05 and b - 0.05 <= q1 for q0, q1 in quiet)
    return [[round(a, 3), round(b, 3), real] for a, b, real in merged if b - a > 0.15 and not silent(a, b)]


def _hard_edges(pieces: list[list], loud: list[bool]) -> list[float]:
    """Source times where a cut lands while they're still talking: those sound abrupt."""
    talking = lambda a, b: sum(loud[int(a / HOP):int(b / HOP)]) > 0.5 * max(1, int((b - a) / HOP))
    hard = []
    for i, (a, b, _) in enumerate(pieces):
        if i and talking(a, a + 0.1):
            hard.append(a)
        if i < len(pieces) - 1 and talking(b - 0.1, b):
            hard.append(b)
    return hard


def _retime(t: float, pieces: list[list]) -> float:
    """A source time on the cut's timeline (a time between parts snaps to the nearest edge of the nearest part)."""
    pos = 0.0
    for a, b, _ in pieces:
        if a <= t <= b:
            return pos + t - a
        pos += b - a
    best, pos = None, 0.0
    for a, b, _ in pieces:
        gap = a - t if t < a else t - b
        if best is None or gap < best[0]:
            best = (gap, pos + min(max(t, a), b) - a)
        pos += b - a
    return best[1]


def _shown(t0: float, t1: float, pieces: list, speed: float) -> list[tuple[float, float, float, float]]:
    """The source seconds a cut's timeline shows from t0 to t1, in the order it shows them, each with the part it's in."""
    out, pos = [], 0.0
    for a, b, *_ in pieces:
        length = (b - a) / speed
        lo, hi = max(t0, pos), min(t1, pos + length)
        if lo < hi:
            out.append((a + (lo - pos) * speed, a + (hi - pos) * speed, a, b))
        pos += length
    return out


def _on_new_cut(s: float, e: float, part: tuple[float, float], pieces: list, speed: float) -> list[tuple[float, float]]:
    """Where source seconds s to e of an old part are on a new cut's timeline: (start, length), in the part that's the
    old one now (the one sharing most of its seconds). Parts next to each other can share a moment of the source (the
    breath at a cut), so going by the seconds alone could find a moment twice."""
    best, pos, at = None, 0.0, []
    for a, b, *_ in pieces:
        shared = min(b, part[1]) - max(a, part[0])
        if shared > 0 and (best is None or shared > best[0]):
            best = (shared, a, b, pos)
        pos += (b - a) / speed
    if not best:
        return []
    _, a, b, pos = best
    lo, hi = max(s, a), min(e, b)
    return [(pos + (lo - a) / speed, (hi - lo) / speed)] if lo < hi else []


def _move_with_the_cut(props: dict, old: dict, pieces: list, speed: float, duration: float) -> list[str]:
    """Cutting again moves the graphics, push-ins and whip pans with what they were over, the way an editor's timeline
    does: each starts where the first of its moment still in the cut now is, and lasts as long as what's left of it
    (a clip removed from under it shortens it; a clip moved takes it along). One that ran to the end of the reel runs
    to the new end. One over nothing that's still in the cut goes; returns what went."""
    o_pieces, o_speed, o_end = old["pieces"], old.get("speed", 1.0), props.get("durationSeconds", 0)
    gone = []

    def move(item: dict) -> dict | None:
        kept = [k for s, e, a, b in _shown(item["start"], item["end"], o_pieces, o_speed) for k in _on_new_cut(s, e, (a, b), pieces, speed)]
        if not kept:
            return None
        start = kept[0][0]
        end = duration if item["end"] >= o_end - 0.05 else min(duration, start + sum(n for _, n in kept))
        return {**item, "start": round(start, 4), "end": round(max(end, start + 1 / FPS), 4)}

    graphics = []
    for g in props.get("graphics", []):
        moved = move(g)
        if moved:
            graphics.append(moved)
        else:
            gone.append(f"{g.get('type')} at {g['start']:.1f}s")
    if "graphics" in props:
        props["graphics"] = graphics
    if "zooms" in props:
        props["zooms"] = [z for z in map(move, props["zooms"]) if z]
    if "chapters" in props:
        at = [move({"start": c, "end": c + 1 / FPS}) for c in props["chapters"]]
        props["chapters"] = [c["start"] for c in at if c and c["start"] > 0]
    return gone


def _framing(pieces: list[list], speed: float) -> tuple[list[float], list[dict]]:
    """Where the jump cuts are, and each part's framing (normal or punched in). The framing comes from the part's
    own place in the source, not from how many cuts came before, so dropping one sentence doesn't change the look
    of everything after it; when two neighbours land on the same one, the later one takes a third."""
    cuts, framing, pos, raws = [], [], 0.0, []
    for a, b, real in pieces:
        if real or not framing:
            raw = int(hashlib.md5(f"{a:.2f}".encode()).hexdigest(), 16) % 2 if framing else 0
            scale = 1.06 if raw else 1.0
            if raws and raw == raws[-1]:
                scale = 1.1 if framing[-1]["scale"] != 1.1 else 1.03
            raws.append(raw)
            framing.append({"at": round(pos / speed, 4), "scale": scale})
            if pos:
                cuts.append(round(pos / speed, 4))
        pos += b - a
    return cuts, framing


def _listing(words: list[dict]) -> str:
    lines, cur = [], []
    for i, w in enumerate(words):
        if i and w["s"] - words[i - 1]["e"] >= 0.6:
            if cur:
                lines.append(cur)
            lines.append(f"   (pause {w['s'] - words[i - 1]['e']:.1f}s)")
            cur = []
        cur.append(i)
        if w["w"].endswith((".", "?", "!")):
            lines.append(cur)
            cur = []
    if cur:
        lines.append(cur)
    return "\n".join(x if isinstance(x, str) else f"[{_stamp(words[x[0]]['s'])}] " + " ".join(f"{i}:{words[i]['w']}" for i in x)
                     for x in lines)


def _stamp(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}"


def _parse_keep(spec: str, count: int) -> list[tuple[int, int]]:
    if spec.strip() == "all":
        return [(0, count - 1)]
    keep = []
    for part in spec.replace(" ", "").split(","):
        a, _, b = part.partition("-")
        a, b = int(a), int(b or a)
        if not 0 <= a <= b < count:
            raise SystemExit(f"{part}: words are numbered 0 to {count - 1}.")
        if any(a <= y and x <= b for x, y in keep):
            raise SystemExit(f"{part}: overlaps another range. Each word can be kept once.")
        keep.append((a, b))
    return keep  # in the order they play: a range moved earlier moves that clip


CUT_VERSION = 3  # bump when the picture of a part changes, so no part from an older cut is reused


def _identity(path: Path) -> dict:
    st = path.stat()
    return {"name": path.name, "size": st.st_size, "mtime": round(st.st_mtime, 3)}


def _jobs() -> int:
    """How many ffmpeg encodes to run side by side: their filters mostly use one core each."""
    return max(1, min(4, (os.cpu_count() or 2) // 2))


def _cut_video(folder: Path, src: Path, pieces: list[list], speed: float, say=print, x: float = 0.5) -> int:
    """cut.mp4 from the parts. Each part's picture is encoded on its own and kept in .cut/ by what it is (the source,
    where, how fast), so cutting again (a new ending, a sentence dropped, the same words) only encodes the parts that
    are new, and the parts are joined as they are. The sound is made whole every time, so no join clicks. Returns how
    many parts were already there."""
    from concurrent.futures import ThreadPoolExecutor

    store = folder / ".cut"
    store.mkdir(exist_ok=True)
    source = _identity(src)
    # Where the 9:16 frame sits across a wider video (0 left edge, 0.5 middle, 1 right edge); the middle keeps the
    # names parts always had, so cuts made before this was a choice are still reused.
    files = [store / (hashlib.sha256(json.dumps([CUT_VERSION, source, a, b, speed, *([x] if x != 0.5 else [])]).encode()).hexdigest()[:24] + ".mp4")
             for a, b, _ in pieces]
    todo = [(a, b, f) for (a, b, _), f in zip(pieces, files) if not f.exists()]
    # HDR phone footage is tone-mapped to normal colours in each part, after the crop so it's done at 1080x1920
    # rather than 4K; normal footage gets exactly the command it always did.
    colour, tags = "format=yuv420p", []
    if todo:
        say(f"Cutting {src.name}: {len(todo)} of {len(pieces)} parts to encode…")
        stream = video.video_stream(src)
        if video.is_hdr(stream):
            # The scale below leaves the picture TV range, whatever the source was.
            colour, tags = video.sdr_filter({**stream, "color_range": "tv"}), video.BT709
            say(f"{src.name} was filmed in HDR; converting it to normal colours"
                f"{'' if video.has_zscale() else ' (approximately: this ffmpeg has no zscale)'}.")

    def encode(job):
        a, b, f = job
        n = max(1, round((b - a) / speed * FPS))
        tmp = f.with_suffix(".part.mp4")
        # Each part starts at zero (a seek lands a little after it) and is exactly its frames, so joining them leaves
        # no missing frames. Phones tag their videos "rotate 90°"; the frames come out upright, so the tag is dropped.
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(src), "-an", "-vf",
                            f"setpts=(PTS-STARTPTS)/{speed},fps={FPS},scale=1080:1920:force_original_aspect_ratio=increase:out_range=tv,"
                            f"crop=1080:1920:(iw-1080)*{x}:(ih-1920)/2,setsar=1,{colour},sidedata=delete:type=DISPLAYMATRIX,tpad=stop_mode=clone:stop={n}",
                            "-frames:v", str(n), "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-g", str(2 * FPS), *tags, str(tmp)],
                           capture_output=True, text=True)
        if r.returncode:
            tmp.unlink(missing_ok=True)
            raise SystemExit(f"ffmpeg failed:\n{r.stderr[-2000:]}")
        tmp.replace(f)

    with ThreadPoolExecutor(_jobs()) as pool:
        list(pool.map(encode, todo))
    for old in store.iterdir():  # parts no cut uses any more
        if old not in files:
            old.unlink(missing_ok=True)

    inputs, graph = [], []
    for i, (a, b, _) in enumerate(pieces):
        inputs += ["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(src)]
        # Each part's sound is exactly as long as its picture, so the voice stays in sync to the last word.
        n = max(1, round((b - a) / speed * FPS)) / FPS
        graph.append(f"[{i + 1}:a]asetpts=PTS-STARTPTS,aformat=channel_layouts=stereo:sample_rates=48000,atempo={speed},"
                     f"afade=t=in:d={FADE_IN},afade=t=out:st={max(0, (b - a) / speed - FADE_OUT):.3f}:d={FADE_OUT},"
                     f"apad=whole_dur={n:.6f},atrim=end={n:.6f}[a{i}]")
    graph.append("".join(f"[a{i}]" for i in range(len(pieces))) + f"concat=n={len(pieces)}:v=0:a=1[ac]")
    graph.append("[ac]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,aformat=channel_layouts=stereo[a]")
    listing = store / "parts.txt"
    listing.write_text("ffconcat version 1.0\n" + "".join(f"file '{f}'\n" for f in files))
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), *inputs,
                        "-filter_complex", ";".join(graph), "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac",
                        "-b:a", "192k", "-movflags", "+faststart", str(folder / "cut.mp4")], capture_output=True, text=True)
    listing.unlink(missing_ok=True)
    if r.returncode:
        raise SystemExit(f"ffmpeg failed:\n{r.stderr[-2000:]}")
    return len(pieces) - len(todo)


def cut(folder: Path, spec: str | None, say=print, speed: float = 1.0, zoom: bool = True, x: float | None = None) -> None:
    """Without `spec`, the numbered transcript to choose from and how long the edit will take. With it, cut.mp4
    (vertical 1080x1920, 30 fps, loudness-normalised) and props.json with every kept word timed on it, keeping anything
    else already there. `x` is where the vertical frame sits across a wider video (0 left, 0.5 middle, 1 right);
    left out, it stays where the last cut of this video put it."""
    src = _source(folder)
    words = json.loads(src.with_suffix(".words.json").read_text())
    if not spec:
        say(_listing(words))
        say(f"\nCut with: --video-cut {folder} <word ranges in the order they play, like 0-40,45-80, or all> [--speed 1.1] [--x 0.5]")
        say(_estimate(src))
        return
    if not 0.8 <= speed <= 1.3:
        raise SystemExit("--speed should be between 0.8 and 1.3; faster sounds rushed.")
    length = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                                  capture_output=True, text=True, check=True).stdout.strip())
    keep = _parse_keep(spec, len(words))
    if x is None:
        try:
            last = json.loads((folder / "cutlist.json").read_text())
            x = float(last.get("x", 0.5)) if last.get("source") == _identity(src) else 0.5
        except (OSError, ValueError):
            x = 0.5
    if not 0 <= x <= 1:
        raise SystemExit("--x is where the vertical frame sits across the video: 0 (left edge) to 1 (right edge), 0.5 the middle.")
    loud = _loud(src)
    pieces = _pieces(words, keep, _quiet_runs(loud), loud, length)
    if not pieces:
        raise SystemExit("Nothing left to keep.")
    # Whole frames per part, so every cut lands exactly on a frame.
    pieces = [[a, round(min(length, a + max(1, round((b - a) / speed * FPS)) / FPS * speed), 4), real] for a, b, real in pieces]
    out = folder / "cut.mp4"
    done = _cut_video(folder, src, pieces, speed, say, x)
    say(f"Cut {src.name} into {len(pieces)} parts" + (f" ({done} of them kept from the last cut)" if done else "") + ".")

    # Every word in a kept range is on the new timeline, so nothing they say goes uncaptioned. Fixes made to the
    # words earlier (spelling, emphasis) carry over when a reel is cut again.
    props_path = folder / "props.json"
    props = json.loads(props_path.read_text()) if props_path.exists() else {}
    try:
        old = json.loads((folder / "cutlist.json").read_text())
        old = old if old.get("source") == _identity(src) and old.get("pieces") else None
    except (OSError, ValueError):
        old = None
    before = {w["i"]: w for w in props.get("words", []) if "i" in w}
    timed = []
    for i in dict.fromkeys(i for a, b in keep for i in range(a, b + 1)):
        s, e = _retime(words[i]["s"], pieces) / speed, _retime(words[i]["e"], pieces) / speed
        word = {"text": before.get(i, {}).get("text", words[i]["w"]), "start": round(s, 3), "end": round(max(e, s + 0.08), 3), "i": i}
        if before.get(i, {}).get("emph"):
            word["emph"] = True
        timed.append(word)
    cuts, framing = _framing(pieces, speed)
    duration = sum(b - a for a, b, _ in pieces) / speed
    gone = _move_with_the_cut(props, old, pieces, speed, duration) if old else []
    props.update({"video": "cut.mp4", "durationSeconds": round(duration, 4), "words": timed, "cuts": cuts, "framing": framing})
    if not zoom:
        props["style"] = {**props.get("style", {}), "zoomCuts": False}
    props_path.write_text(json.dumps(props, indent=1))
    # What cut.mp4 is made of, so a render can tell which seconds of the reel stayed the same after cutting again.
    (folder / "cutlist.json").write_text(json.dumps({"keep": spec, "speed": speed, "pieces": [[a, b] for a, b, _ in pieces],
                                                     "version": CUT_VERSION, "source": _identity(src), "video": _identity(out), "x": x}))
    say(f"{out}: {duration:.1f}s from {length:.1f}s. Its words, timed on the new video, are in {props_path}"
        " (fix any misheard word there).")
    if old:
        say("Graphics moved with what they were over." + (f" These were only over what's no longer in the cut, so they're gone: {', '.join(gone)}." if gone else ""))
    say("\nThe reel's script (/ marks a cut):\n" + " / ".join(" ".join(words[i]["w"] for i in range(a, b + 1)) for a, b in keep) + "\n")
    hard = _hard_edges(pieces, loud)
    if hard:
        near = lambda t: min(range(len(words)), key=lambda i: min(abs(words[i]["s"] - t), abs(words[i]["e"] - t)))
        say("These cuts land mid-speech and will sound abrupt; cut at a pause instead, or keep the word: "
            + ", ".join(f"near {near(t)}:{words[near(t)]['w']} ({_stamp(t)})" for t in hard))


# How long an edit takes on this computer, said before they're promised a time. Rates measured on a 4-CPU Ken computer
# (Dec 2026), scaled by this one's CPUs: cutting runs about 2x real time at 1080x1920 (slower from 4K or HDR, which
# are scaled and converted first), the reel's render about 4 minutes for a minute of reel with graphics, and
# --video-captions about 1.6x real time.
def _estimate(src: Path) -> str:
    stream = video.video_stream(src)
    try:
        length = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                                      capture_output=True, text=True, check=True).stdout.strip())
    except (subprocess.CalledProcessError, ValueError):
        return ""
    w, h = int(stream.get("width") or 0), int(stream.get("height") or 0)
    turned = [str(stream.get("tags", {}).get("rotate", ""))] + [str(d.get("rotation", "")) for d in stream.get("side_data_list") or []]
    if any(r.lstrip("-") in ("90", "270") for r in turned):  # phones film sideways and say so (tag or side data)
        w, h = h, w
    slow = 4 / max(1, min(8, os.cpu_count() or 4))
    heavy = 2.5 if w * h > 2_500_000 else 1.0
    heavy *= 1.5 if video.is_hdr(stream) else 1.0
    minutes = lambda sec: max(1, round(sec * slow / 60))
    shape = "wider than 9:16, so the vertical frame is cut from it (--x moves it)" if w > h * 9 / 16 * 1.05 else "vertical"
    return (f"\nThis video: {length / 60:.1f} min, {w}x{h}, {shape}{', HDR' if video.is_hdr(stream) else ''}. Rough time here: "
            f"cutting all of it about {minutes(length / 2 * heavy)} min (a part of it, less); a reel's render about "
            f"{minutes(240)} min per minute of reel; captions burned into the whole cut with --video-captions about "
            f"{minutes(length / 1.6)} min. Say these times, not a guess.")


def _ass_time(t: float) -> str:
    cs = max(0, round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_colour(css: str, alpha: int = 0) -> str:
    """#RRGGBB as ASS's &HAABBGGRR."""
    css = css.lstrip("#")
    if len(css) == 3:
        css = "".join(c * 2 for c in css)
    try:
        r, g, b = int(css[0:2], 16), int(css[2:4], 16), int(css[4:6], 16)
    except ValueError:
        r = g = b = 255
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


BUNDLED_FONTS = {"inter": "Inter", "montserrat": "Montserrat Black", "montserrat black": "Montserrat Black", "instrument serif": "Instrument Serif"}


def _pages(words: list[dict], within_ms: float) -> list[list[dict]]:
    """Words grouped into the pages the reel shows, the way @remotion/captions' TikTok-style pages do it: a word
    joins the page while it starts within `within_ms` of the page's first word."""
    pages: list[list[dict]] = []
    for w in words:
        if pages and (w["start"] - pages[-1][0]["start"]) * 1000 < within_ms:
            pages[-1].append(w)
        else:
            pages.append([w])
    return pages


def captions_ass(props: dict, width: int, height: int) -> tuple[str, str]:
    """The ASS file that draws the reel's captions as the kit's Remotion captions look (each word appears as it's
    said, emphasized words larger in the accent), and the font it asked for that isn't one of the bundled ones (or "")."""
    style = props.get("style") or {}
    asked = str(style.get("font") or "Inter")
    font = BUNDLED_FONTS.get(asked.strip().lower(), "Inter")
    missing = "" if asked.strip().lower() in BUNDLED_FONTS else asked
    scale = width / 1080
    size = round((style.get("captionSize") or 62) * 1.2 * scale)  # ASS sizes run smaller than CSS pixels
    text = _ass_colour(str(style.get("textColor") or "#FFFFFF"))
    accent = _ass_colour(str(style.get("accent") or style.get("textColor") or "#FFFFFF"))
    bold = -1 if (style.get("captionWeight") or 600) >= 600 else 0
    margin_v = round((style.get("captionY") or 610) * height / 1920)
    side = max(0, round((width - 900 * scale) / 2))
    head = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\nPlayResY: {height}\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\n"
        f"Style: Cap,{font},{size},{text},{text},&H00000000,&H90000000,{bold},0,0,0,100,100,0,0,1,0,{max(1, round(3 * scale))},2,"
        f"{side},{side},{margin_v},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    words = [w for w in props.get("words", []) if str(w.get("text", "")).strip()]
    pages = _pages(words, style.get("wordsPerPageMs") or 1100)
    upper = bool(style.get("uppercase"))
    lines = []
    for i, page in enumerate(pages):
        start = page[0]["start"]
        nxt = pages[i + 1][0]["start"] if i + 1 < len(pages) else float("inf")
        end = min(nxt, page[-1]["end"] + 0.4)
        if end - start < 0.15:
            continue
        shown = []
        for w in page:
            word = str(w["text"]).strip().replace("{", "(").replace("}", ")").replace("\\", "/")
            if w.get("emph"):
                word = f"{{\\1c{accent}\\fscx130\\fscy130}}{word}{{\\1c{text}\\fscx100\\fscy100}}"
            elif upper:
                word = word.upper()
            shown.append(word)
        # One line per word said so far: the words still to come are laid out but fully transparent (shadow too), so
        # the page doesn't move as it fills in.
        for k, w in enumerate(page):
            a = start if k == 0 else max(start, w["start"])
            b = end if k + 1 == len(page) else max(a, min(end, page[k + 1]["start"]))
            if b - a < 0.01:
                continue
            later = " ".join(shown[k + 1:])
            body = " ".join(shown[:k + 1]) + (f" {{\\alpha&HFF&}}{later}" if later else "")
            lines.append(f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Cap,,0,0,0,,{body}")
    return head + "\n".join(lines) + "\n", missing


def _filter_path(path: Path) -> str:
    """A path inside an ffmpeg filter argument (Windows drive colons and backslashes escaped)."""
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def has_filter(name: str) -> bool:
    if not shutil.which("ffmpeg"):
        return False
    r = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True)
    return any(line.split()[1:2] == [name] for line in r.stdout.splitlines())


def captions(folder: Path, say=print, out_name: str = "captioned.mp4") -> Path:
    """cut.mp4 with its words burned in by ffmpeg in one pass: for a long video (a full talk, a 5-minute version) where
    drawing every caption in Chrome would take most of an hour. Same words, size, place and colours as the reel's
    captions; each word appears as it's said, without the reel's little rise. Graphics aren't drawn here."""
    props = _props(folder)
    src = folder / props.get("video", "cut.mp4")
    if not src.exists():
        raise SystemExit(f"No {src.name}: cut the video first with --video-cut.")
    if not has_filter("ass"):
        raise SystemExit("This computer's ffmpeg can't draw captions (no libass). Use --video-render instead.")
    stream = video.video_stream(src)
    width, height = int(stream.get("width") or 1080), int(stream.get("height") or 1920)
    ass, missing = captions_ass(props, width, height)
    sub = folder / "captions.ass"
    sub.write_text(ass, encoding="utf-8")
    if missing:
        say(f"{missing} isn't one of the fonts this can use (Inter, Montserrat, Instrument Serif); using Inter.")
    if props.get("graphics"):
        say("Graphics aren't drawn by --video-captions, only the captions; --video-render draws both.")
    fonts = SOURCE / "template" / "src" / "fonts"
    out = folder / out_name
    tmp = out.with_suffix(".part.mp4")
    started = time.monotonic()
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf",
                        f"ass='{_filter_path(sub)}':fontsdir='{_filter_path(fonts)}'", "-c:v", "libx264", "-preset", "veryfast",
                        "-crf", "19", "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(tmp)],
                       capture_output=True, text=True)
    if r.returncode:
        tmp.unlink(missing_ok=True)
        raise SystemExit(f"ffmpeg failed:\n{r.stderr[-2000:]}")
    tmp.replace(out)
    say(f"Captioned {out} in {round(time.monotonic() - started)}s ({out.stat().st_size / 1e6:.1f} MB).")
    return out


def _props(folder: Path) -> dict:
    path = folder / "props.json"
    if not path.exists():
        if (folder / "reel.json").exists():
            raise SystemExit("This video was made with Ken's older video tools. Cut it again with --video-cut "
                             "(the same ranges) to switch it to the new ones, then move its graphics into props.json.")
        raise SystemExit(f"No {path}: cut the video first with --video-cut.")
    return json.loads(path.read_text())


def _node(home: Path, folder: Path, args: list[str]) -> int:
    """Runs one of the kit's scripts in the reel's folder, its output going straight to Ken."""
    node = node_dir(home) / "bin" / "node"
    return subprocess.run([str(node) if node.exists() else "node", *args], cwd=folder, env=_env(home)).returncode


def _sdr_clips(folder: Path, props: dict, say=print) -> None:
    """Clips a graphic shows (props.graphics[].props.src) come from the same phone as the source, so an HDR one is
    converted to normal colours in place, once (afterwards it's normal and left alone). They're Ken's copies in
    the reel's folder, never the original."""
    for g in props.get("graphics") or []:
        src = (g.get("props") or {}).get("src")
        path = folder / src if isinstance(src, str) else None
        if not path or path.suffix.lower() not in (".mov", ".mp4", ".m4v", ".mkv") or not path.is_file():
            continue
        stream = video.video_stream(path)
        if not video.is_hdr(stream):
            continue
        say(f"{src} was filmed in HDR; converting it to normal colours.")
        tmp = path.with_name(f".sdr-{path.name}")
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-vf", video.sdr_filter(stream), "-c:v", "libx264",
                            "-preset", "veryfast", "-crf", "18", *video.BT709, "-c:a", "aac", str(tmp)], capture_output=True, text=True)
        if r.returncode:
            tmp.unlink(missing_ok=True)
            raise SystemExit(f"ffmpeg failed converting {src}:\n{r.stderr[-2000:]}")
        tmp.replace(path)


# The fast way keeps what it drew so the next edit only redraws what changed: its graphics are ProRes, about 1 MB a
# frame, so a reel full of graphics leaves a couple of GB. A disk without this much free would fill mid-render.
FAST_NEEDS_FREE = 3 * 1024**3


def _room_for_fast(folder: Path) -> bool:
    try:
        return shutil.disk_usage(folder).free >= FAST_NEEDS_FREE
    except OSError:
        return True


# Every version gets its own name (reel-v1.mp4, reel-v2.mp4, ...): a phone or a chat that has seen reel.mp4 shows that
# one again, and they thought the change wasn't made. reel.mp4 is the newest version too (the same file, no extra
# room), and only the last few versions are kept.
KEEP_VERSIONS = 3
_VERSION = re.compile(r"reel-v(\d+)\.mp4")


def _versions(folder: Path) -> list[int]:
    return sorted(int(m.group(1)) for p in folder.glob("reel-v*.mp4") if (m := _VERSION.fullmatch(p.name)))


def _new_version(folder: Path, out: Path) -> Path:
    n = (_versions(folder) or [0])[-1] + 1
    version = folder / f"reel-v{n}.mp4"
    try:
        os.link(out, version)
    except OSError:
        shutil.copyfile(out, version)
    for old in _versions(folder)[:-KEEP_VERSIONS]:
        (folder / f"reel-v{old}.mp4").unlink(missing_ok=True)
    return version


# What Ken has noted about their videos, wherever it put it (memory/video-style.md, or a line in a brand's or their
# preferences' note): shown with every stills and render, so each version is checked against what they already said
# instead of Ken having to remember to look.
STYLE_WORDS = re.compile(r"video|reel|caption|subtitle|font|hook|cut|edit|music|sound|colou?r|text|style|pace|transition", re.I)


def style_notes(home: Path, limit: int = 60) -> str:
    memory = home / "memory"
    style = memory / "video-style.md"
    lines = []
    if style.is_file():
        lines += [f"video-style.md: {line.strip()}" for line in style.read_text(errors="replace").splitlines() if line.strip()]
    for note in sorted(memory.glob("*.md")) if memory.is_dir() else []:
        if note == style:
            continue
        lines += [f"{note.name}: {line.strip()[:200]}" for line in note.read_text(errors="replace").splitlines()
                  if line.strip() and STYLE_WORDS.search(line)]
    if not lines:
        return ""
    more = f"\n(and {len(lines) - limit} more lines in memory/)" if len(lines) > limit else ""
    return "What you've saved about their videos: check this version against it.\n" + "\n".join(lines[:limit]) + more


# Drawn leftovers of a reel (all made again if it's edited later), cleared from reels not touched for a few days when
# the disk runs low: a full disk stopped jobs and had them picking files to delete. Their footage and reels stay.
LEFTOVERS = (".layers", ".bundle", "chunks", "checks")
LOW_DISK = 5 * 1024**3
LEFTOVER_AGE = 3 * 86400


def _clear_old_leftovers(folder: Path, say=print, now: float | None = None) -> None:
    if folder.parent.name != "videos":  # only ever among their reels
        return
    try:
        if shutil.disk_usage(folder).free >= LOW_DISK:
            return
    except OSError:
        return
    now = now or time.time()
    freed = 0
    for other in folder.parent.iterdir():
        if other == folder or not other.is_dir() or now - other.stat().st_mtime < LEFTOVER_AGE:
            continue
        for name in LEFTOVERS:
            junk = other / name
            if junk.is_dir():
                freed += sum(f.stat().st_size for f in junk.rglob("*") if f.is_file())
                shutil.rmtree(junk, ignore_errors=True)
    if freed:
        say(f"The disk was nearly full: cleared {freed / 1e9:.1f} GB of drawing leftovers from older reels (their videos are kept).")


def render(home: Path, folder: Path, say=print, plan: bool = False, final: bool = False) -> Path:
    """reel.mp4, ready to post. The fast way checks its own result; if that fails, or the reel has whip pans
    (chapters), which only the slow way does, or the disk has no room for what the fast way keeps, Chrome draws
    the whole reel instead: slower, always right, and it keeps nothing.
    Every version is the real file: the browser preview went black for the owner and couldn't be made to always play
    (2026-12-02), and an MP4 plays everywhere. Speed comes from redrawing only what an edit changed. `final` is kept so
    older instructions that pass --final still work; it changes nothing."""
    props = _props(folder)
    if not plan:
        _sdr_clips(folder, props, say)
        _clear_old_leftovers(folder, say)
    _project(home, folder, say)
    out = folder / "reel.mp4"
    extra = ["--plan"] if plan else []
    if not plan and out.exists():
        if not _versions(folder):  # made before versions had names: it's their first
            _new_version(folder, out)
        out.unlink()  # reel.mp4 is the newest version's file too: a new render must never write into it
    if props.get("chapters") or not _room_for_fast(folder):
        code = _node(home, folder, ["render.mjs", str(folder), str(out), *extra])
    else:
        code = _node(home, folder, ["compose.mjs", str(folder), str(out), *extra])
        if code and not plan:
            say("The fast render didn't check out; drawing the whole reel in Chrome instead (slower).")
            code = _node(home, folder, ["render.mjs", str(folder), str(out)])
    if code:
        raise SystemExit("Rendering failed; the lines above say why.")
    if plan:
        return out
    version = _new_version(folder, out)
    say(f"\nThis is version {version.stem.split('-v')[1]}: send {version} (its own name, so their phone never shows an older one).")
    if notes := style_notes(home):
        say("\n" + notes)
    return version


def _hsl(rgb) -> str:
    import colorsys

    return "#%02X%02X%02X" % tuple(round(c * 255) for c in colorsys.hls_to_rgb(*rgb))


def colors(folder: Path, say=print) -> dict:
    """The colours of what's on camera (their clothes, the room, plants, sky), so each reel's palette comes from its
    own footage: its colours, most present first, a brighter version of each for text over the video, and a light and
    a dark tinted by the room. Raw material, not a palette: Ken picks."""
    import colorsys

    import numpy as np

    found = [p for p in folder.glob("source.*") if p.suffix.lower() not in (".json", ".srt", ".txt")]
    if not found:
        raise SystemExit(f"Copy the video into {folder} as source.<ext> first.")
    length = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(found[0])],
                                  capture_output=True, text=True, check=True).stdout.strip() or 0)
    # About 16 frames across the video, small: colour, not detail. HDR footage is read as it'll look in the reel.
    stream = video.video_stream(found[0])
    sdr = f",{video.sdr_filter(stream)}" if video.is_hdr(stream) else ""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(found[0]), "-vf", f"fps={16 / max(length, 1):.4f},scale=48:84{sdr}",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    px = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.float32) / 255
    mx, mn = px.max(1), px.min(1)
    light = (mx + mn) / 2
    chroma = mx - mn
    sat = np.where(chroma == 0, 0, chroma / (1 - np.abs(2 * light - 1) + 1e-6))
    r, g, b = px.T
    hue = np.where(mx == r, ((g - b) / (chroma + 1e-6)) % 6, np.where(mx == g, (b - r) / (chroma + 1e-6) + 2, (r - g) / (chroma + 1e-6) + 4)) * 60
    # Skin is everywhere in a talking video and makes a poor accent: count it far less.
    skin = (hue > 5) & (hue < 45) & (sat > 0.15) & (sat < 0.7) & (light > 0.25) & (light < 0.8)
    vivid = (sat > 0.3) & (light > 0.15) & (light < 0.85)
    weight = np.where(skin, 0.15, 1.0) * sat * vivid

    bins = (hue // 20).astype(int) % 18
    found_colors = []
    for k in np.argsort(-np.bincount(bins, weights=weight, minlength=18)):
        pick = (bins == k) & vivid & ~skin
        share = float(pick.mean())
        if share < 0.004:
            continue
        h = float(np.median(hue[pick])) / 360
        found_colors.append({"hex": _hsl((h, float(np.median(light[pick])), float(np.median(sat[pick])))), "share": round(share * 100, 1),
                             "hue": round(h * 360), "bright": _hsl((h, 0.62, 0.8))})
        if len(found_colors) == 4:
            break

    # A light and a dark tinted by the room's overall hue, for panels and text that belong to the footage.
    hx, hy = np.cos(np.radians(hue)) * sat, np.sin(np.radians(hue)) * sat
    room = (np.degrees(np.arctan2(hy.mean(), hx.mean())) % 360) / 360
    result = {"colors": found_colors, "room": {"light": _hsl((room, 0.94, 0.22)), "dark": _hsl((room, 0.11, 0.2))},
              "overall": {"lightness": round(float(light.mean()), 2), "saturation": round(float(sat.mean()), 2)}}
    say(json.dumps(result, indent=1))
    say("The footage's own colours, if you want them: use them or not, your call.")
    if not found_colors:
        say("The footage is mostly neutral (greys, whites, skin): the palette can come from their brand or the topic.")
    return result


def stills(home: Path, folder: Path, times: list[str], say=print) -> None:
    """A few frames of the reel without rendering it, side by side in checks/sheet.jpg."""
    _sdr_clips(folder, _props(folder), say)
    _project(home, folder, say)
    if not times or _node(home, folder, ["stills.mjs", str(folder), *times]):
        raise SystemExit("Usage: --video-stills <folder> <seconds...>")
    if notes := style_notes(home):
        say("\n" + notes)


def main(argv: list[str], home: Path) -> None:
    say = lambda line: print(line, flush=True)
    folder = lambda: Path(os.path.expanduser(argv[1])).resolve()
    if argv[0] == "--video-setup":
        setup(home, say)
    elif argv[0] == "--video-cut" and len(argv) > 1:
        rest, speed = argv[2:], 1.0
        if "--speed" in rest:
            i = rest.index("--speed")
            speed = float(rest[i + 1])
            del rest[i:i + 2]
        x = None
        if "--x" in rest:
            i = rest.index("--x")
            x = float(rest[i + 1])
            del rest[i:i + 2]
        zoom = "--no-zoom" not in rest
        cut(folder(), " ".join(a for a in rest if a != "--no-zoom") or None, say, speed=speed, zoom=zoom, x=x)
    elif argv[0] == "--video-render" and len(argv) > 1:
        render(home, folder(), say, plan="--plan" in argv[2:], final="--final" in argv[2:])
    elif argv[0] == "--video-captions" and len(argv) > 1:
        rest = argv[2:]
        captions(folder(), say, rest[rest.index("--out") + 1] if "--out" in rest else "captioned.mp4")
    elif argv[0] == "--video-colors" and len(argv) > 1:
        colors(folder(), say)
    elif argv[0] == "--video-stills" and len(argv) > 1:
        stills(home, folder(), argv[2:], say)
    else:
        raise SystemExit(__doc__)


def path_entry(home: Path) -> str:
    return str(node_dir(home) / "bin")


if __name__ == "__main__":
    main(sys.argv[1:], Path(os.environ.get("KEN_HOME", Path.home() / ".ken")))
