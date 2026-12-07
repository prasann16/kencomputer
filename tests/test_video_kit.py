import json
import os
import shutil
import subprocess

import pytest

import video_kit as v



def drew(folder, args, calls, code=0):
    """A stand-in for the kit's scripts: notes which ran, and a render that worked leaves its file."""
    calls.append(args[0])
    if not code:
        (folder / "reel.mp4").write_bytes(args[0].encode())
    return code

def words(*spans):
    return [{"w": f"w{i}", "s": s, "e": e} for i, (s, e) in enumerate(spans)]


def loud_for(quiet, length):
    """Talking everywhere except the quiet stretches, every 20 ms."""
    return [not any(q0 <= i * v.HOP < q1 for q0, q1 in quiet) for i in range(int(length / v.HOP))]


def pieces(w, keep, quiet, length):
    return v._pieces(w, keep, quiet, loud_for(quiet, length), length)


def test_cut_ends_where_the_voice_stops_not_where_whisper_says():
    # Whisper stretched "w1" across the pause after it; the audio says the voice stopped at 1.3.
    w = words((0.5, 0.9), (0.9, 3.0), (3.1, 3.5))
    quiet = [(0.0, 0.45), (1.3, 3.05), (3.6, 4.0)]
    assert pieces(w, [(0, 1), (2, 2)], quiet, 4)[0] == [0.3, 1.6, True]  # a breath before, the fade after, nothing of w2


def test_the_last_word_of_the_reel_gets_a_moment_to_settle():
    w = words((0.5, 0.9), (0.9, 1.3))
    last = pieces(w, [(0, 1)], [(0.0, 0.45), (1.3, 4.0)], 4)[-1]
    assert last[1] == pytest.approx(1.3 + v.END_HOLD)


def test_a_long_pause_inside_is_shortened_not_removed():
    w = words((0.2, 1.0), (3.0, 3.6))
    p = pieces(w, [(0, 1)], [(1.0, 3.0), (3.6, 4.0)], 4)
    assert len(p) == 2 and p[0][2] and not p[1][2]  # the second part isn't a real cut, so no punch-in there
    assert (p[0][1] - 1.0) + (3.0 - p[1][0]) == pytest.approx(v.KEEP_PAUSE)


def test_a_cut_never_reaches_back_into_a_dropped_word():
    w = words((0.2, 0.6), (0.6, 0.9), (0.9, 1.5))  # "um" (w1) right before w2, no pause between
    assert pieces(w, [(0, 0), (2, 2)], [(1.5, 2.0)], 2)[-1][0] >= 0.9


def test_every_kept_word_lands_on_the_new_timeline():
    p = [[1.0, 2.0, True], [5.0, 6.0, True]]
    assert v._retime(1.5, p) == 0.5
    assert v._retime(5.5, p) == 1.5
    assert v._retime(2.2, p) == 1.0  # just after a part: its nearest edge
    assert v._retime(4.9, p) == 1.0  # just before the next one: its start


def test_hard_edges_are_reported():
    p = [[0.0, 0.5, True], [1.0, 1.5, True]]
    assert v._hard_edges(p, [True] * 100) == [0.5, 1.0]
    assert v._hard_edges(p, [False] * 100) == []


def test_framing_starts_normal_and_only_real_cuts_count():
    cuts, framing = v._framing([[0.0, 3.0, True], [10.0, 13.0, True], [13.7, 15.0, False], [20.0, 22.0, True]], 1.0)
    assert framing[0] == {"at": 0.0, "scale": 1.0}
    assert cuts == [3.0, 7.3]  # the shortened pause at 6.0 isn't a jump cut
    assert [f["at"] for f in framing] == [0.0, 3.0, 7.3]
    assert len({f["scale"] for f in framing[:2]}) == 2  # neighbours never share a framing


def test_keep_ranges_and_listing():
    assert v._parse_keep("0-2, 4", 6) == [(0, 2), (4, 4)]
    assert v._parse_keep("all", 6) == [(0, 5)]
    with pytest.raises(SystemExit):
        v._parse_keep("3-9", 6)
    assert v._parse_keep("4-5,0-2", 6) == [(4, 5), (0, 2)]  # moved: plays in this order
    with pytest.raises(SystemExit, match="overlaps"):
        v._parse_keep("0-3,2-4", 6)
    w = [{"w": "Hi.", "s": 0, "e": 0.3}, {"w": "So", "s": 1.5, "e": 1.7}, {"w": "yes", "s": 1.7, "e": 2}]
    assert v._listing(w) == "[0:00.0] 0:Hi.\n   (pause 1.2s)\n[0:01.5] 1:So 2:yes"


def test_render_falls_back_to_chrome_when_the_fast_way_fails(tmp_path, monkeypatch):
    (tmp_path / "props.json").write_text(json.dumps({"durationSeconds": 5}))
    calls = []
    monkeypatch.setattr(v, "_project", lambda *a, **k: None)
    monkeypatch.setattr(v, "_room_for_fast", lambda folder: True)
    monkeypatch.setattr(v, "_node", lambda home, folder, args: drew(folder, args, calls, 1 if args[0] == "compose.mjs" else 0))
    v.render(tmp_path, tmp_path, say=lambda *_: None)
    assert calls == ["compose.mjs", "render.mjs"]


def test_a_disk_without_room_renders_the_plain_way(tmp_path, monkeypatch):
    """The fast way keeps a couple of GB per reel; with less than that free, Chrome draws it all and keeps nothing."""
    (tmp_path / "props.json").write_text(json.dumps({"durationSeconds": 5}))
    monkeypatch.setattr(v, "_project", lambda *a, **k: None)
    for free, expected in ((v.FAST_NEEDS_FREE - 1, ["render.mjs"]), (v.FAST_NEEDS_FREE, ["compose.mjs"])):
        calls = []
        monkeypatch.setattr(v, "_node", lambda home, folder, args: drew(folder, args, calls))
        monkeypatch.setattr(v.shutil, "disk_usage", lambda p: type("U", (), {"free": free})())
        v.render(tmp_path, tmp_path, say=lambda *_: None)
        assert calls == expected


def test_whip_pans_go_straight_to_chrome(tmp_path, monkeypatch):
    (tmp_path / "props.json").write_text(json.dumps({"durationSeconds": 5, "chapters": [2.0]}))
    calls = []
    monkeypatch.setattr(v, "_project", lambda *a, **k: None)
    monkeypatch.setattr(v, "_node", lambda home, folder, args: drew(folder, args, calls))
    v.render(tmp_path, tmp_path, say=lambda *_: None)
    assert calls == ["render.mjs"]


def test_a_reel_from_the_older_tools_asks_to_be_cut_again(tmp_path):
    (tmp_path / "reel.json").write_text("{}")
    with pytest.raises(SystemExit, match="Cut it again"):
        v.render(tmp_path, tmp_path)


def test_a_machine_built_with_the_kit_skips_setup(tmp_path, monkeypatch):
    kit = tmp_path / "kit"
    (kit / "node_modules").mkdir(parents=True)
    monkeypatch.setenv("KEN_VIDEO_KIT", str(kit))
    assert v.kit_dir(tmp_path) == kit
    assert v.ready(tmp_path)
    assert v.setup(tmp_path, say=lambda *_: None) == kit  # no Node download, no npm


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_the_look_takes_its_colours_from_the_footage(tmp_path):
    # A grey room with a green jacket: the accent is the jacket's green, not a fixed house colour.
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=0x808080:s=96x168:d=2", "-f", "lavfi",
                    "-i", "color=c=0x1F8A4C:s=40x60:d=2", "-filter_complex", "[0][1]overlay=28:90", "-pix_fmt", "yuv420p",
                    str(tmp_path / "source.mp4")], check=True)
    found = v.colors(tmp_path, say=lambda _: None)
    hue = found["colors"][0]["hue"]
    assert 120 <= hue <= 170
    assert found["colors"][0]["bright"].startswith("#")
    assert set(found["room"]) == {"light", "dark"} and "suggested" not in found  # raw material, not a palette


# ------------------------------------------------------------------ no house look (Round 23)

KIT = v.SOURCE / "template"


def test_the_kit_has_no_house_look():
    """Unset, a reel is plain: no serif, no cream paper or orange, no grain, no paper texture, no hand-drawn marks."""
    theme = (KIT / "src" / "theme.ts").read_text()
    for house in ("#FF7A3D", "#F3EEE4", "#1A1814", '?? "Serif"', 'paperTexture !== false'):
        assert house not in theme, house
    assert 'grain === true' in (KIT / "src" / "Reel.tsx").read_text()
    assert 'style.grain === true' in (KIT / "compose.mjs").read_text()
    assert 'marks: style.marks ?? "none"' in theme
    # No ready-made graphics to fall back on: every reel's are made for it.
    assert sorted(p.name for p in (KIT / "src" / "graphics").iterdir()) == ["design.tsx", "index.ts", "layout.tsx"]


def test_graphics_float_over_the_video_unless_asked():
    import re
    index = (KIT / "src" / "graphics" / "index.ts").read_text()
    placements = re.findall(r'placement: "(\w+)"', index)
    assert placements and set(placements) == {"over"}
    assert '"design"' in index or "design:" in index
    assert '?? "over"' in (KIT / "compose.mjs").read_text() and '?? "over"' in (KIT / "render.mjs").read_text()


def test_any_google_font_by_name():
    fonts = (KIT / "src" / "typefaces.ts").read_text()
    assert "fonts.googleapis.com/css2?family=" in fonts
    theme = (KIT / "src" / "theme.ts").read_text()
    assert 'Serif: "Instrument Serif"' in theme  # older saved styles still get the face they meant


def test_the_skill_leaves_the_design_to_ken():
    import re
    folder = v.SOURCE.parent.parent / "skills" / "video"
    skill = re.sub(r"\s+", " ", " ".join(p.read_text() for p in sorted(folder.glob("*.md"))))
    assert "no house style" in skill and "your call" in skill
    for gone in ("design.md", "Craft rules", "Restraint", "basics.tsx", "Every reel gets infographics"):
        assert gone not in skill, gone


def test_a_reel_missing_kit_files_gets_them_back_and_keeps_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr(v, "setup", lambda home, say=print: tmp_path / "kit")
    (tmp_path / "kit" / "node_modules").mkdir(parents=True)
    graphics = tmp_path / "reel" / "src" / "graphics"
    graphics.mkdir(parents=True)
    (graphics / "index.ts").write_text("// Ken's own registry")
    (graphics / "mine.tsx").write_text("// Ken's graphic")
    v._project(tmp_path, tmp_path / "reel", lambda *_: None)
    assert (tmp_path / "reel" / "src" / "index.ts").exists() and (tmp_path / "reel" / "src" / "Reel.tsx").exists()
    assert (graphics / "index.ts").read_text() == "// Ken's own registry" and (graphics / "mine.tsx").exists()


def test_webpack_cache_is_off():
    """Its name includes outDir, which changes with every bundle, so it was never read and only filled the disk."""
    src = (KIT / "lib.mjs").read_text()
    assert "enableCaching: false" in src and 'rmSync(resolve("node_modules/.cache/webpack")' in src


def test_cutting_again_moves_graphics_with_what_they_were_over():
    # Three clips of the source, 10 s each at normal speed: 0-10 shows 100-110, 10-20 shows 200-210, 20-30 shows 300-310.
    old = {"pieces": [[100, 110], [200, 210], [300, 310]], "speed": 1.0}
    reel = lambda: {"durationSeconds": 30, "graphics": [
        {"type": "chip", "start": 0.1, "end": 30},     # the whole reel
        {"type": "card", "start": 12, "end": 15},      # over the middle clip
        {"type": "list", "start": 22, "end": 26},      # over the last clip
        {"type": "span", "start": 8, "end": 22}],      # across all three
        "zooms": [{"start": 23, "end": 25}], "chapters": [20]}
    at = lambda props: {g["type"]: (g["start"], g["end"]) for g in props["graphics"]}

    # The middle clip removed: what was after it moves up 10 s; the card over it goes; the span loses its middle.
    props = reel()
    gone = v._move_with_the_cut(props, old, [[100, 110, True], [300, 310, True]], 1.0, 20)
    assert gone == ["card at 12.0s"]
    assert at(props) == {"chip": (0.1, 20), "list": (12, 16), "span": (8, 12)}
    assert props["zooms"] == [{"start": 13, "end": 15}] and props["chapters"] == [10]

    # The last two clips swapped: the list travels with its clip, the card with its.
    props = reel()
    v._move_with_the_cut(props, old, [[100, 110, True], [300, 310, True], [200, 210, True]], 1.0, 30)
    assert at(props)["list"] == (12, 16) and at(props)["card"] == (22, 25)

    # The ending 5 s longer: the chip still runs to the end; nothing else moves.
    props = reel()
    assert v._move_with_the_cut(props, old, [[100, 110, True], [200, 210, True], [300, 315, True]], 1.0, 35) == []
    assert at(props) == {"chip": (0.1, 35), "card": (12, 15), "list": (22, 26), "span": (8, 22)}

    # Faster speech (1.1x): the same moments, sooner.
    props = reel()
    v._move_with_the_cut(props, old, [[100, 110, True], [200, 210, True], [300, 310, True]], 1.1, 30 / 1.1)
    assert at(props)["card"] == (round(12 / 1.1, 4), round(15 / 1.1, 4))

    # Parts next to each other sharing a moment of the source (the breath at a cut, as in the Day 1 reel): a graphic
    # follows its own part, not every part with those seconds in it.
    old = {"pieces": [[100, 110.4], [110, 120], [200, 210]], "speed": 1.0}
    props = {"durationSeconds": 30.4, "graphics": [{"type": "find", "start": 10.4, "end": 20.4}]}
    v._move_with_the_cut(props, old, [[110, 120, True], [200, 210, True]], 1.0, 20)
    assert props["graphics"] == [{"type": "find", "start": 0, "end": 10}]


# ---- Captions burned in by ffmpeg, for long videos.
def timed(*texts, gap=0.4):
    return [{"text": t, "start": round(i * gap, 3), "end": round(i * gap + 0.3, 3)} for i, t in enumerate(texts)]


def test_long_video_captions_page_like_the_reel():
    pages = v._pages(timed("a", "b", "c", "d", "e"), 1100)
    assert [[w["text"] for w in p] for p in pages] == [["a", "b", "c"], ["d", "e"]]


def test_long_video_captions_show_each_word_as_it_is_said():
    words = timed("Most", "of", "you")
    words[2]["emph"] = True
    ass, missing = v.captions_ass({"words": words, "style": {"accent": "#FFD400"}}, 1080, 1920)
    lines = [l for l in ass.splitlines() if l.startswith("Dialogue:")]
    # One state per word; the words still to come are there but fully transparent, so the line doesn't move.
    assert len(lines) == 3
    assert lines[0].endswith("Most {\\alpha&HFF&}of {\\1c&H0000D4FF\\fscx130\\fscy130}you{\\1c&H00FFFFFF\\fscx100\\fscy100}")
    assert "alpha" not in lines[2] and missing == ""
    assert v.captions_ass({"words": words, "style": {"font": "Space Grotesk"}}, 1080, 1920)[1] == "Space Grotesk"


def test_long_video_captions_keep_the_reels_place_and_size():
    ass, _ = v.captions_ass({"words": timed("hi"), "style": {"captionY": 700, "captionSize": 50, "font": "Montserrat"}}, 1080, 1920)
    style = next(l for l in ass.splitlines() if l.startswith("Style: Cap,"))
    assert style.startswith("Style: Cap,Montserrat Black,60,") and style.endswith(",90,90,700,1")


@pytest.mark.skipif(not v.has_filter("ass"), reason="no ffmpeg with libass")
def test_long_video_captions_burn_in(tmp_path):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=270x480:r=30", "-f", "lavfi", "-i",
                    "sine=f=300", "-t", "2", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(tmp_path / "cut.mp4")], check=True)
    (tmp_path / "props.json").write_text(json.dumps({"video": "cut.mp4", "durationSeconds": 2, "words": timed("one", "two")}))
    out = v.captions(tmp_path, say=lambda *_: None)
    frame = subprocess.run(["ffmpeg", "-v", "error", "-ss", "0.6", "-i", str(out), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                           capture_output=True, check=True).stdout
    assert max(frame) > 200  # white caption text over the gray


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_the_vertical_frame_can_sit_anywhere_across_a_wide_video(tmp_path):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=960x540:r=30[l];color=c=blue:s=960x540:r=30[r];[l][r]hstack",
                    "-f", "lavfi", "-i", "sine=f=300", "-t", "2", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(tmp_path / "source.mp4")], check=True)
    (tmp_path / "source.words.json").write_text(json.dumps(words((0.2, 0.6), (0.8, 1.2))))
    colour = lambda: subprocess.run(["ffmpeg", "-v", "error", "-ss", "0.5", "-i", str(tmp_path / "cut.mp4"), "-frames:v", "1", "-vf", "scale=1:1",
                                     "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    v.cut(tmp_path, "all", say=lambda *_: None, x=0.0)
    left = colour()
    assert left[0] > left[2]  # red: the left half
    v.cut(tmp_path, "all", say=lambda *_: None)  # no --x: it stays where it was
    assert colour() == left
    v.cut(tmp_path, "all", say=lambda *_: None, x=1.0)
    right = colour()
    assert right[2] > right[0]  # blue: the right half
    assert json.loads((tmp_path / "cutlist.json").read_text())["x"] == 1.0


def test_every_drawing_says_what_went_wrong_in_the_browser():
    """A font that didn't load fell back to Inter inside the browser, the render said nothing, and Ken told them the
    font was changed. Every drawing call hands the browser's warnings and errors on (lib.mjs: onBrowserLog), and
    every render and stills ends by saying them (tellProblems)."""
    import re
    from pathlib import Path
    kit = Path(__file__).resolve().parent.parent / "video" / "kit" / "template"
    for name in ("compose.mjs", "render.mjs", "stills.mjs"):
        text = (kit / name).read_text()
        calls = re.findall(r"await render(?:Frames|Media|Still)\(\{.*?\}\);", text, re.S)
        assert calls and all("onBrowserLog" in c for c in calls), name
        assert "tellProblems(" in text, name


def test_every_version_has_its_own_name_and_only_the_last_few_stay(tmp_path, monkeypatch):
    """Every version was reel.mp4, so a phone that had shown it showed the old one again and they thought the change
    wasn't made."""
    folder = tmp_path / "videos" / "trip"
    folder.mkdir(parents=True)
    (folder / "props.json").write_text(json.dumps({"durationSeconds": 5}))
    (folder / "reel.mp4").write_bytes(b"made before versions had names")
    monkeypatch.setattr(v, "_project", lambda *a, **k: None)
    monkeypatch.setattr(v, "_room_for_fast", lambda folder: True)
    n = iter(range(2, 99))
    monkeypatch.setattr(v, "_node", lambda home, f, args: (f / "reel.mp4").write_bytes(f"version {next(n)}".encode()) and 0)
    said = []
    first = v.render(tmp_path, folder, say=said.append)
    assert first.name == "reel-v2.mp4" and (folder / "reel-v1.mp4").read_bytes() == b"made before versions had names"
    assert any("send " + str(first) in line for line in said)
    for _ in range(4):
        newest = v.render(tmp_path, folder, say=lambda *_: None)
    assert newest.name == "reel-v6.mp4" and sorted(p.name for p in folder.glob("reel-v*.mp4")) == ["reel-v4.mp4", "reel-v5.mp4", "reel-v6.mp4"]
    assert (folder / "reel-v5.mp4").read_bytes() == b"version 5"  # a new render never wrote into an older version
    assert (folder / "reel.mp4").read_bytes() == b"version 6"


def test_stills_and_renders_show_what_ken_saved_about_their_videos(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    assert v.style_notes(tmp_path) == ""
    (memory / "maryna-preferences.md").write_text("Lives in Porto.\nCaptions: classic white, never italic.\n")
    (memory / "kuku.md").write_text("Brand deal, paid in March.\nReels for Kuku: fast cuts, a bit of music.\n")
    notes = v.style_notes(tmp_path)
    assert "maryna-preferences.md: Captions: classic white, never italic." in notes
    assert "kuku.md: Reels for Kuku: fast cuts, a bit of music." in notes
    assert "Porto" not in notes and "March" not in notes


def test_a_nearly_full_disk_clears_drawing_leftovers_of_old_reels_only(tmp_path, monkeypatch):
    videos = tmp_path / "videos"
    old, recent, now_ = videos / "old", videos / "recent", videos / "now"
    for f in (old, recent, now_):
        (f / ".layers").mkdir(parents=True)
        (f / ".layers" / "piece.mov").write_bytes(b"x" * 1000)
        (f / "reel-v1.mp4").write_bytes(b"theirs")
    os.utime(old, (0, 0))
    monkeypatch.setattr(v.shutil, "disk_usage", lambda p: type("U", (), {"free": v.LOW_DISK + 1})())
    v._clear_old_leftovers(now_, say=lambda *_: None)
    assert (old / ".layers").exists()  # room to spare: nothing touched
    monkeypatch.setattr(v.shutil, "disk_usage", lambda p: type("U", (), {"free": 1})())
    v._clear_old_leftovers(now_, say=lambda *_: None)
    assert not (old / ".layers").exists() and (old / "reel-v1.mp4").exists()
    assert (recent / ".layers").exists() and (now_ / ".layers").exists()
