"""How long a request will take, so the window can fill its progress bar instead of only spinning.

Nearly all the time goes to the model, and the model's time depends on the PC's GPU and on how many files it is
shown. So the app learns from its own requests on this PC: how long the first call (picking the folder) takes,
how many seconds each file of a part adds, and how long questions, searches and cleanups take. These few numbers
are kept in ~/.local-assistant/timings.json and start from what the RX 5600 XT measured.

One request runs at a time (app.py holds a lock), so this module keeps the running request's estimate itself:
app.py calls begin(), the agent calls expect() whenever it knows more (after the first call, after each part),
and the page gets elapsed and total seconds from status().
"""

import json
import time
from pathlib import Path

FILE = Path.home() / ".local-assistant" / "timings.json"
DEFAULTS = {"first": 6.5,      # the first call: which folder, or ask/refuse (median 6.5 s on the RX 5600 XT)
            "part_base": 4.0,  # one part costs part_base + per_file * files (25 s for 14 files, 44 s for 26)
            "per_file": 1.5,
            "files": 25,       # files in the last part, for the guess made before the folder is known
            "question": 15.0, "search": 8.0, "cleanup": 30.0}
WEIGHT = 0.3  # how much one new request moves a learned number

_learned = None
_job = None   # {"started", "total", "paused"}: seconds since started (not counting the model loading) and expected


def _numbers() -> dict:
    global _learned
    if _learned is None:
        _learned = dict(DEFAULTS)
        try:
            saved = json.loads(FILE.read_text(encoding="utf-8"))
            _learned.update({k: float(v) for k, v in saved.items() if k in DEFAULTS and float(v) > 0})
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return _learned


def guess(what: str, files: int = None) -> float:
    """Expected seconds: guess("first"), guess("part", files=30), guess("question")."""
    n = _numbers()
    if what == "part":
        return n["part_base"] + n["per_file"] * (n["files"] if files is None else files)
    return n[what]


def learn(what: str, seconds: float, files: int = None):
    """Moves the learned number towards what this request took. A part teaches the seconds per file."""
    n = _numbers()
    if seconds <= 0:
        return
    if what == "part":
        if not files:
            return
        n["per_file"] += WEIGHT * (max(0.1, (seconds - n["part_base"]) / files) - n["per_file"])
        n["files"] = files
    elif what in n:
        n[what] += WEIGHT * (seconds - n[what])
    else:
        return
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        FILE.write_text(json.dumps({k: round(v, 3) for k, v in n.items()}, indent=1), encoding="utf-8")
    except OSError:
        pass  # only the estimate gets worse


def begin():
    """A new request starts: no estimate until the agent says what it will do."""
    global _job
    _job = {"started": time.time(), "total": None, "paused": 0.0, "last": time.time()}


def expect(seconds_left: float):
    """From now on the request should need about seconds_left more."""
    if _job is not None:
        _job["total"] = _elapsed() + max(0.0, seconds_left)


def end():
    global _job
    _job = None


def _elapsed() -> float:
    return time.time() - _job["started"] - _job["paused"]


def status(loading: bool = False) -> dict:
    """{"elapsed": s, "total": s or None} for the running request. While the model is still loading the clock
    of the estimate stands still, because loading is shown on its own and the estimate is for the model's work."""
    if _job is None:
        return {"elapsed": 0, "total": None}
    now = time.time()
    if loading:
        _job["paused"] += now - _job["last"]
    _job["last"] = now
    total = _job["total"]
    return {"elapsed": round(_elapsed(), 1), "total": None if total is None else round(total, 1)}
