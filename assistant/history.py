"""A record of past requests for the History page: when, what was asked, how long it took and what changed.

Each request is one entry. A plan that is applied gets the numbers of what really happened (files moved, renamed,
sent to the Recycle Bin and their size, app folders cleaned up); Undo marks it undone, so its numbers no longer
count. Kept on this PC only, in ~/.local-assistant/history.json, newest last, at most KEEP entries.
"""

import json
import threading
import time
from pathlib import Path

FILE = Path.home() / ".local-assistant" / "history.json"
KEEP = 1000

_lock = threading.Lock()


def _read() -> list:
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write(entries: list):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(entries[-KEEP:], indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(FILE)  # a crash mid-write never leaves half a file


def add(text: str, kind: str, started: float, seconds: float, folder: str = "", **details) -> int:
    """A finished request. kind: organize (a plan of changes), cleanup, search, question, answer, refused, error.
    Returns its id, for applied() later."""
    with _lock:
        entries = _read()
        entry_id = max((e.get("id", 0) for e in entries), default=0) + 1
        entries.append({"id": entry_id, "at": round(started, 1), "text": text[:300], "kind": kind,
                        "folder": folder, "seconds": round(seconds, 1), "status": "planned" if kind in
                        ("organize", "cleanup") else "done", **details})
        _write(entries)
        return entry_id


def applied(entry_id: int, log: str, seconds: float, **done):
    """The plan of entry_id was applied: what changed, the undo log (so Undo can find the entry) and how long the
    changes took."""
    _update(entry_id, status="applied", log=Path(log).name, applied_at=round(time.time(), 1),
            apply_seconds=round(seconds, 1), done=done)


def undone(log: str):
    """Undo reversed the run written to this undo log."""
    name = Path(log).name
    with _lock:
        entries = _read()
        for e in reversed(entries):
            if e.get("log") == name and e.get("status") == "applied":
                e["status"] = "undone"
                _write(entries)
                return


def _update(entry_id: int, **fields):
    with _lock:
        entries = _read()
        for e in entries:
            if e.get("id") == entry_id:
                e.update(fields)
                _write(entries)
                return


def entries() -> list:
    """All entries, newest first."""
    with _lock:
        return list(reversed(_read()))


def totals(items: list) -> dict:
    """What all the applied (and not undone) runs did, and how long every request took."""
    t = {"requests": len(items), "seconds": 0.0, "runs": 0, "moved": 0, "renamed": 0, "deleted": 0, "deleted_kb": 0,
         "app_folders": 0, "app_kb": 0, "since": min((e.get("at", 0) for e in items), default=None)}
    for e in items:
        t["seconds"] += e.get("seconds", 0) + e.get("apply_seconds", 0)
        if e.get("status") != "applied":
            continue
        d = e.get("done", {})
        t["runs"] += 1
        for k in ("moved", "renamed", "deleted", "deleted_kb", "app_folders", "app_kb"):
            t[k] += d.get(k, 0)
    t["seconds"] = round(t["seconds"])
    return t


def clear():
    with _lock:
        FILE.unlink(missing_ok=True)
