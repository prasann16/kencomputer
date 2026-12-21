#!/usr/bin/env python3
"""Ken's own addition (not upstream): turn the word timings `transcribe_media` saves (<name>.words.json,
[{"w", "s", "e"}, ...]) into the shape the tools' --words reads ({"words": [{"word", "start", "end"}]}).

    kenwords.py source.words.json -o words.json
"""
import argparse
import json
import sys


def convert(data):
    rows = data.get("words", []) if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError("no list of words in it")
    words = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        text, start, end = r.get("w", r.get("word")), r.get("s", r.get("start")), r.get("e", r.get("end"))
        if text is None or start is None or end is None:
            continue
        words.append({"word": str(text), "start": float(start), "end": float(end)})
    if not words:
        raise ValueError("no timed words in it")
    return {"words": words}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="the .words.json transcribe_media wrote")
    ap.add_argument("-o", "--output", required=True, help="where to write the tools' words file")
    args = ap.parse_args(argv)
    try:
        with open(args.input, encoding="utf-8") as f:
            out = convert(json.load(f))
    except (OSError, ValueError) as e:
        print(f"error: {args.input}: {e}", file=sys.stderr)
        return 1
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"wrote {args.output} ({len(out['words'])} words, {out['words'][-1]['end']:.2f} s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
