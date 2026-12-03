"""Files for the apps tools, handed over by this computer so the AI doesn't have to know how (hosted Ken).

Ken's apps calls go through this computer's own server (web.py /api/apps-mcp) on their way to the host. A file on this
computer named in a call's arguments (a path where a tool wants a video, a picture, an attachment) means nothing to the
apps: here it becomes what the tool can take. A link field (`video_url`, `image_url`…) gets a link anyone can open for
24 hours (their Library: library.py); any other field gets the file staged with the apps (apps.py stage_file). Anything
that fails is left as it was, and the tool says what's wrong as before."""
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


def _handoff(slug: str, key: str, path: Path):
    """What the tool gets instead of the path: a link for a link field, the staged file for anything else."""
    if "url" in key.lower():
        import library
        item = library.add(path)
        return library.call(f"link?id={item}")["url"]
    import apps
    return apps.stage_file(str(path), slug)


def _fix(slug: str, args: object) -> bool:
    if not isinstance(args, dict):
        return False
    changed = False
    for key, value in list(args.items()):
        if isinstance(value, dict):
            changed = _fix(slug, value) or changed
            continue
        path = _local_file(value)
        if not path:
            continue
        try:
            args[key] = _handoff(slug, key, path)
            changed = True
            log.info("apps call %s: handed over %s as %s", slug, path.name, "a link" if "url" in key.lower() else "a file")
        except Exception as e:  # noqa: BLE001 - leave it; the tool says what's wrong
            log.warning("apps call %s: couldn't hand over %s: %s", slug, path.name, e)
    return changed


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
