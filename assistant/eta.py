"""How far along a request is, so the window can fill its progress bar evenly instead of only spinning.

Nearly all the time goes to the model. A request is a few model calls in a row: the first call (which folder, or
ask/refuse), then one call per part of up to 40 files (or the calls of a question or a cleanup). For each call there
are two kinds of numbers, both learned on this PC and kept in ~/.local-assistant/timings.json:
  seconds  how long a call of that kind takes (a part: part_base + per_file * files), for the calls still to come
  tokens   how much the model writes in that call (a part: part_tokens + tokens_per_file * files) and how fast this
           GPU writes (tok_s), for the call that is running now
While a call runs, llama-server says how many tokens it has written so far (its /slots page, see llm.decoded()). So
the bar follows the model's real output, the way a file copy follows the bytes copied, instead of a clock. Before the
model starts writing (it is still reading the prompt), and with Ollama, the learned seconds are used.

One request runs at a time (app.py holds a lock), so this module keeps the running request's state itself: app.py
calls begin() and end(), the agent calls plan() before each kind of step, llm.chat() calls call_begin() and
call_end(), and the page gets elapsed and total seconds from status(). A step can be two parts of a big folder at
once (parallel.py): their calls overlap, llama-server's /slots gives the tokens of both, and what they wrote and
how fast is learned when the last of them ends, as one call.
"""

import json
import threading
import time
from pathlib import Path

FILE = Path.home() / ".local-assistant" / "timings.json"
DEFAULTS = {"first": 6.5,      # seconds: the first call (median 6.5 s on the RX 5600 XT)
            "part_base": 4.0,  # seconds: one part costs part_base + per_file * files (25 s for 14 files, 44 s for 26)
            "per_file": 1.5,
            "files": 25,       # files in the last part, for the guess made before the folder is known
            "question": 15.0, "search": 8.0, "cleanup": 30.0,
            "tok_s": 30.0,              # tokens the model writes per second on this GPU
            "first_tokens": 40.0,       # tokens of the first call's answer
            "part_tokens": 100.0,       # tokens of a part's answer: part_tokens + tokens_per_file * files
            "tokens_per_file": 35.0,
            "question_tokens": 60.0, "cleanup_tokens": 400.0}
WEIGHT = 0.3  # how much one new request moves a learned number

_learned = None
_job = None   # the running request, see begin()
_calls = threading.Lock()  # two parts at once call call_begin/call_end from two threads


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


def tokens(what: str, files: int = None):
    """Expected tokens the model writes in one call of this kind, or None when not known (search)."""
    n = _numbers()
    if what == "part":
        return n["part_tokens"] + n["tokens_per_file"] * (n["files"] if files is None else files)
    return n.get(f"{what}_tokens")


def learn(what: str, seconds: float, files: int = None):
    """Moves the learned seconds towards what this step took. A part teaches the seconds per file."""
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
    _save()


def _learn_call(what: str, files, written: int, per_second: float):
    """What one model call wrote: how many tokens (for that kind of call) and how fast."""
    n = _numbers()
    if per_second and per_second > 0:
        n["tok_s"] += WEIGHT * (per_second - n["tok_s"])
    if written and written > 0:
        if what == "part" and files:
            n["tokens_per_file"] += WEIGHT * (max(1.0, (written - n["part_tokens"]) / files) - n["tokens_per_file"])
        elif f"{what}_tokens" in n:
            n[f"{what}_tokens"] += WEIGHT * (written - n[f"{what}_tokens"])
    _save()


def _save():
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        FILE.write_text(json.dumps({k: round(v, 3) for k, v in _numbers().items()}, indent=1), encoding="utf-8")
    except OSError:
        pass  # only the estimate gets worse


def begin():
    """A new request starts: no estimate until the agent says what it will do."""
    global _job
    now = time.time()
    _job = {"started": now, "paused": 0.0, "last": now,
            "step": None,   # what the model is doing now: kind, files, when it started, seconds expected
            "later": 0.0,   # seconds of the steps after this one
            "call": None,   # the model call running now: when it started, tokens seen and how fast they came
            "pace": None}   # this request's steps took pace times what was expected: the steps after them will too


def plan(what: str, files: int = None, later: float = 0.0):
    """The next model calls are of this kind (a part: of so many files); after them about `later` seconds more.
    While the first call runs (which folder?) the page shows no estimate yet, as Windows shows "Calculating" first."""
    if _job is not None:
        done = _job["step"]
        if done is not None and done["what"] == "part" and done["seconds"] > 0:  # parts tell how fast the rest goes
            pace = (_elapsed() - done["started"]) / done["seconds"]
            _job["pace"] = pace if _job["pace"] is None else (_job["pace"] + pace) / 2
        _job["step"] = {"what": what, "files": files, "started": _elapsed(), "seconds": guess(what, files)}
        _job["later"] = max(0.0, later)


def call_begin():
    with _calls:
        if _job is None:
            return
        if _job["call"] is None:
            _job["call"] = {"started": _elapsed(), "seen": 0, "at": None, "rate": _numbers()["tok_s"],
                            "running": 0, "written": 0, "per_second": 0.0}
        _job["call"]["running"] += 1


def call_end(written: int = None, per_second: float = None):
    """A model call finished: written tokens at per_second (from llama-server's timings or Ollama's counts). Calls
    that ran at the same time are learned together when the last one ends: their tokens and speeds add up."""
    with _calls:
        job = _job
        if job is None or job["call"] is None:
            return
        call, step = job["call"], job["step"]
        call["running"] -= 1
        call["written"] += written or 0
        call["per_second"] += per_second or 0.0
        if call["running"] > 0:
            return
        job["call"] = None
    if step:
        _learn_call(step["what"], step["files"], call["written"] or None, call["per_second"] or None)


def end():
    global _job
    _job = None


def _elapsed() -> float:
    return time.time() - _job["started"] - _job["paused"]


def _left(decoded) -> float:
    """Seconds the step running now still needs."""
    step, call = _job["step"], _job["call"]
    if step is None:
        return 0.0
    expected = tokens(step["what"], step["files"])
    if call is not None and decoded and expected:
        now = _elapsed()
        if call["at"] is not None and decoded > call["seen"] and now > call["at"]:
            speed = (decoded - call["seen"]) / (now - call["at"])  # tokens per second since the last look
            call["rate"] += 0.4 * (speed - call["rate"])            # smoothed, like a file copy's speed
        if decoded != call["seen"]:
            call["seen"], call["at"] = decoded, now
        expected = max(expected, decoded * 1.1)  # writing more than usual: there is still a little left
        return (expected - decoded) / max(1.0, call["rate"])
    return max(0.0, step["seconds"] - (_elapsed() - step["started"]))


def _pace() -> float:
    """How much longer (above 1) or shorter than learned the steps after this one should take: from the parts this
    request has finished and from how fast the model writes right now, like a file copy that goes by its own speed."""
    call, pace = _job["call"], _job["pace"]
    live = _numbers()["tok_s"] / call["rate"] if call is not None and call["seen"] else None
    if live is None:
        return pace or 1.0
    return live if pace is None else (pace + live) / 2


def status(loading: bool = False, decoded=None) -> dict:
    """{"elapsed": s, "total": s or None} for the running request. While the model is still loading the clock
    of the estimate stands still, because loading is shown on its own and the estimate is for the model's work.
    decoded: tokens the model has written so far in the running call (llm.decoded()), None when not known."""
    if _job is None:
        return {"elapsed": 0, "total": None}
    now = time.time()
    if loading:
        _job["paused"] += now - _job["last"]
    _job["last"] = now
    if _job["step"] is None or _job["step"]["what"] == "first":
        return {"elapsed": round(_elapsed(), 1), "total": None}  # which folder, and how big, is not known yet
    total = _elapsed() + _left(decoded) + _job["later"] * _pace()
    return {"elapsed": round(_elapsed(), 1), "total": round(total, 1)}
