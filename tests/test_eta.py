"""The estimated progress bar: how long a request should take, learned from the requests before it on this PC."""

import json
import time

import app as app_module
from assistant import agent, eta, scanner
from conftest import reply


def test_the_estimate_starts_from_the_defaults_and_learns_the_seconds_per_file():
    assert eta.guess("part", files=20) == eta.DEFAULTS["part_base"] + 20 * eta.DEFAULTS["per_file"]
    for _ in range(30):  # this PC is slower: 64 s for 20 files, 3 s per file
        eta.learn("part", 64, files=20)
    assert abs(eta.guess("part", files=20) - 64) < 1
    assert eta.guess("part") == eta.guess("part", files=20)  # the next guess before the folder is known
    eta.learn("first", 10)
    assert eta.DEFAULTS["first"] < eta.guess("first") < 10
    saved = json.loads(eta.FILE.read_text(encoding="utf-8"))
    eta._learned = None  # the app opens again: it starts from what it learned
    assert eta.guess("first") == saved["first"] and abs(eta.guess("part", files=20) - 64) < 1


def test_a_broken_timings_file_gives_the_defaults():
    eta.FILE.write_text("not json", encoding="utf-8")
    assert eta.guess("first") == eta.DEFAULTS["first"]


def test_the_clock_stops_while_the_model_loads(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(eta.time, "time", lambda: now[0])
    eta.begin()
    assert eta.status() == {"elapsed": 0, "total": None}  # nothing is expected until the agent says
    eta.expect(30)
    now[0] += 20
    assert eta.status(loading=True)["elapsed"] == 0
    now[0] += 5
    assert eta.status() == {"elapsed": 5, "total": 30}
    eta.expect(10)  # after a part: what is left from now on
    assert eta.status()["total"] == 15
    eta.end()
    assert eta.status()["total"] is None


def test_the_agent_tells_how_long_each_part_will_take(base, model, monkeypatch):
    files = scanner.files_in(base / "Archive")
    parts = [files[i:i + scanner.MAX_FILES] for i in range(0, len(files), scanner.MAX_FILES)]
    told, learned = [], []
    monkeypatch.setattr(eta, "expect", told.append)
    monkeypatch.setattr(eta, "learn", lambda what, seconds, files=None: learned.append((what, files)))
    model(reply("inspect_folder", folder="Archive"), *[reply("propose_changes", "ok", changes=[]) for _ in parts])
    agent.run("organize archive", base=base)
    assert told[0] == eta.DEFAULTS["first"] + eta.guess("part")  # before the folder is known
    assert told[1:] == [sum(eta.guess("part", files=len(p)) for p in parts[k:]) for k in range(len(parts))]
    assert learned == [("first", None)] + [("part", len(p)) for p in parts]


def test_the_page_gets_the_estimate_while_the_request_runs(base, model, monkeypatch):
    a = app_module.App(base, model=None)
    model(reply(text="Downloads has a few files."))
    gate = __import__("threading").Event()
    real = agent.Session.run
    monkeypatch.setattr(agent.Session, "run", lambda self, text, progress=None: (gate.wait(5), real(self, text))[1])
    a.start("what is in downloads? don't change anything")
    eta.expect(40)
    st = a.status()
    assert st["running"] and st["estimate"]["total"] >= 40
    gate.set()
    for _ in range(50):
        if not a.status()["running"]:
            break
        time.sleep(0.1)
    st = a.status()
    assert not st["running"] and st["estimate"] is None
