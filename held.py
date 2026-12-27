"""A chat's command that runs long carries on by itself, and the chat stays free (brains.py runs every chat command
through this). It runs the command; if it ends within `after` seconds, its output and exit code are passed straight
back, as if it had run directly. If it's still going, it's left running on its own, a note in the held folder says so,
and this returns at once: Ken's engine watches the folder and, when the command ends, tells that chat what came of it
(engine._watch_held). Nothing is stopped or lost, and it doesn't depend on the AI remembering to hand long work off.

Usage: held.py <held_dir> <chat> <after seconds> <command, base64>
In the Mac app there is no Python to run this file with: the app's own program runs it as `--held <the same four>`."""
from __future__ import annotations

import base64
import json
import secrets
import subprocess
import sys
import time
from pathlib import Path


def run(held: Path, chat: str, after: float, command: str) -> int:
    held.mkdir(parents=True, exist_ok=True)
    rid = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    log, code = held / f"{rid}.log", held / f"{rid}.code"
    with open(log, "wb") as out:
        # Its own session, so it outlives this process and Claude Code's command; its exit code goes to a file, since
        # whoever notices it ended isn't its parent.
        child = subprocess.Popen(["bash", "-c", 'bash -c "$1"; echo $? > "$2"', "held", command, str(code)],
                                 stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + after
    while child.poll() is None and time.monotonic() < deadline:
        time.sleep(0.1)
    if child.poll() is not None:
        sys.stdout.write(log.read_text(errors="replace"))
        sys.stdout.flush()
        status = int(code.read_text().strip() or 0) if code.exists() else child.returncode
        log.unlink(missing_ok=True)
        code.unlink(missing_ok=True)
        return status
    (held / f"{rid}.json").write_text(json.dumps({"chat": chat, "command": command, "pid": child.pid,
                                                   "started": time.time(), "log": str(log), "code": str(code)}))
    so_far = log.read_text(errors="replace").splitlines()[-15:]
    print("\n".join(so_far))
    print(f"\n[Still running after {after:g} s, so it carries on in the background and this chat is free. When it ends, "
          "what came of it comes to this chat by itself: don't wait for it, check on it or run it again. Tell them it's "
          f"running and carry on. (Its output so far is above; all of it is in {log}.)]")
    return 0


def main(args: list[str]) -> int:
    held, chat, after, encoded = args[:4]
    return run(Path(held), chat, float(after), base64.b64decode(encoded).decode())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
