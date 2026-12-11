"""Files for the apps tools, handed over by this computer so the AI doesn't have to know how (hosted Ken).

Ken's apps calls go through this computer's own server (web.py /api/apps-mcp) on their way to the host. A file on this
computer named in a call's arguments (a path where a tool wants a video, a picture, an attachment) means nothing to the
apps: here it becomes what the tool can take, exactly as the tool's schema says (read by the host: apps.py file_fields).
An input marked `file_uploadable` gets the file staged with the apps (apps.py stage_file); a link input (`video_url`…)
gets a link anyone can open for 24 hours (their Library: library.py); any other input is left alone. Anything that
fails is left as it was, and the tool says what's wrong as before."""
from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger("ken.apps_files")

# Where their files can be: Ken's home, the temp folder (a path anywhere else is left alone).
ROOTS = (Path(os.environ.get("KEN_HOME", str(Path.home() / ".ken"))).expanduser(), Path("/tmp"))


def _local_file(value: object) -> Path | None:
    if not isinstance(value, str) or "\n" in value or len(value) > 1000 or not (value.startswith("~") or Path(value).is_absolute()):
        return None
    try:
        p = Path(value).expanduser().resolve()
        if not p.is_file() or not any(p.is_relative_to(r.resolve()) for r in ROOTS):
            return None
    except (OSError, ValueError):
        return None
    return p


def _handoff(slug: str, kind: str, path: Path):
    """What the tool gets instead of the path: the staged file for a file input, a link for a link input."""
    if kind == "link":
        import keeper
        import library
        item = keeper.keep(Path(os.environ.get("KEN_HOME", str(Path.home() / ".ken"))), path) or library.add(path)
        return library.call(f"link?id={item}")["url"]
    import apps
    return apps.stage_file(str(path), slug)


def _fields(slug: str) -> dict:
    import apps
    return apps.file_fields(slug)


def _fix(slug: str, args: object) -> bool:
    """Every path to a file of theirs in a tool's arguments, handed over as the tool's schema says that input takes:
    a file (`file_uploadable`) or a link. An input that's neither is left alone, and so is everything when the schema
    can't be read."""
    if not isinstance(args, dict) or not slug or not _has_file(args):
        return False
    try:
        fields = _fields(slug)
    except Exception as e:  # noqa: BLE001 - leave it; the tool says what's wrong
        log.warning("apps call %s: couldn't read which inputs take files: %s", slug, e)
        return False
    kinds = {**{f: "link" for f in fields.get("links", [])}, **{f: "file" for f in fields.get("files", [])}}
    changed = False

    def walk(value, where: str):
        nonlocal changed
        if isinstance(value, dict):
            for k, v in list(value.items()):
                at = f"{where}.{k}" if where else k
                new = walk(v, at)
                if new is not v:
                    value[k] = new
            return value
        if isinstance(value, list):
            for i, v in enumerate(value):
                new = walk(v, f"{where}[]")
                if new is not v:
                    value[i] = new
            return value
        path = _local_file(value)
        kind = kinds.get(where)
        if not path or not kind:
            return value
        try:
            out = _handoff(slug, kind, path)
            changed = True
            log.info("apps call %s: handed over %s as %s (%s)", slug, path.name, "a file" if kind == "file" else "a link", where)
            return out
        except Exception as e:  # noqa: BLE001 - leave it; the tool says what's wrong
            log.warning("apps call %s: couldn't hand over %s: %s", slug, path.name, e)
            return value

    walk(args, "")
    return changed


def _has_file(value: object) -> bool:
    if isinstance(value, dict):
        return any(_has_file(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_file(v) for v in value)
    return _local_file(value) is not None


def rewrite(body: object) -> bool:
    """Every tools/call in an MCP request (one, or a batch), changed in place; True when anything changed."""
    changed = False
    for m in body if isinstance(body, list) else [body]:
        if not isinstance(m, dict) or m.get("method") != "tools/call" or not isinstance(m.get("params"), dict):
            continue
        params = m["params"]
        name, args = str(params.get("name") or ""), params.get("arguments")
        tools = args.get("tools") if isinstance(args, dict) else None
        if name == "COMPOSIO_MULTI_EXECUTE_TOOL" and isinstance(tools, list):
            for t in tools:
                if isinstance(t, dict):
                    changed = _fix(str(t.get("tool_slug") or ""), t.get("arguments")) or changed
        elif not name.startswith("COMPOSIO_"):
            changed = _fix(name, args) or changed
    return changed
