"""Claude Code SessionEnd hook: copy the finished session's transcript into
conversations/ for the next `extract`.

Reads the hook's JSON from stdin. Best effort and always exits 0: failing to
save a transcript must never show up as an error in Claude Code.
"""
import json
import shutil
import sys
from pathlib import Path

from .paths import ENTITIES_FILE, CONVERSATIONS_DIR


def main(argv=None):
    try:
        payload = json.load(sys.stdin)
        source = Path(payload["transcript_path"])
        # A bare filename, so a session id can't steer the copy elsewhere.
        name = Path(payload.get("session_id") or source.stem).name
        if source.is_file() and ENTITIES_FILE.exists():
            CONVERSATIONS_DIR.mkdir(exist_ok=True)
            shutil.copy2(source, CONVERSATIONS_DIR / f"{name}.jsonl")
    except Exception:
        pass
    return 0
