"""The progress bar: how far along a request is. Learned timings for the steps still to come, and the tokens the
model has written so far for the step running now."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import app as app_module
from assistant import agent, eta, llm, scanner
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


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(eta.time, "time", lambda: now[0])
    return now


def test_the_clock_stops_while_the_model_loads(clock):
    eta.begin()
    assert eta.status() == {"elapsed": 0, "total": None}  # nothing is expected until the agent says
    eta.plan("question", later=10)
    clock[0] += 20
    assert eta.status(loading=True)["elapsed"] == 0
    clock[0] += 5
    assert eta.status() == {"elapsed": 5, "total": eta.DEFAULTS["question"] + 10}
    eta.end()
    assert eta.status()["total"] is None


def test_the_running_call_follows_the_tokens_the_model_writes(clock):
    eta.begin()
    eta.plan("part", files=10, later=20)  # expects 100 + 35 * 10 = 450 tokens at 30 per second
    eta.call_begin()
    clock[0] += 3  # still reading the prompt: the learned seconds count
    assert eta.status(decoded=None)["total"] == eta.guess("part", files=10) + 20
    clock[0] += 2
    assert eta.status(decoded=150) == {"elapsed": 5, "total": 5 + 300 / 30 + 20}
    clock[0] += 2  # 100 tokens in 2 s: faster than learned, so less is left, and the later steps go faster too
    rate = 30 + 0.4 * (50 - 30)
    assert eta.status(decoded=250)["total"] == round(7 + 200 / rate + 20 * 30 / rate, 1)
    clock[0] += 10
    rate += 0.4 * (35 - rate)
    left = eta.status(decoded=600)["total"] - 17 - 20 * 30 / rate  # more than expected: a little left, never negative
    assert 0 < left < 3
    eta.call_end(written=800, per_second=40)  # learns: (800 - 100) / 10 = 70 tokens per file, 40 per second
    n = eta._numbers()
    assert n["tokens_per_file"] == pytest.approx(35 + 0.3 * 35) and n["tok_s"] == pytest.approx(33)


def test_no_estimate_until_the_folder_is_known_then_parts_set_the_pace(clock):
    eta.begin()
    eta.plan("first", later=60)
    clock[0] += 5
    assert eta.status() == {"elapsed": 5, "total": None}  # the page shows "working" without a bar yet
    eta.plan("part", files=10, later=2 * eta.guess("part", files=10))
    assert eta.status()["total"] == 5 + 3 * eta.guess("part", files=10)
    clock[0] += eta.guess("part", files=10) / 2  # the first part took half the learned time
    eta.plan("part", files=10, later=eta.guess("part", files=10))
    assert eta.status()["total"] == pytest.approx(clock[0] - 1000 + 1.5 * eta.guess("part", files=10), abs=0.1)


def test_the_agent_says_what_each_step_is(base, model, monkeypatch):
    files = scanner.files_in(base / "Archive")
    parts = [files[i:i + scanner.MAX_FILES] for i in range(0, len(files), scanner.MAX_FILES)]
    planned, learned = [], []
    monkeypatch.setattr(eta, "plan", lambda what, files=None, later=0.0: planned.append((what, files, later)))
    monkeypatch.setattr(eta, "learn", lambda what, seconds, files=None: learned.append((what, files)))
    model(reply("inspect_folder", folder="Archive"), *[reply("propose_changes", "ok", changes=[]) for _ in parts])
    agent.run("organize archive", base=base)
    assert planned[0] == ("first", None, eta.guess("part"))  # before the folder is known
    assert planned[1:] == [("part", len(p), sum(eta.guess("part", files=len(q)) for q in parts[k + 1:]))
                           for k, p in enumerate(parts)]
    assert learned == [("first", None)] + [("part", len(p)) for p in parts]


class FakeLlamaServer(BaseHTTPRequestHandler):
    decoded = 0

    def do_GET(self):
        body = [{"id": 0, "is_processing": True, "next_token": [{"n_decoded": self.decoded}]},  # b11803: a list
                {"id": 1, "is_processing": False, "next_token": {"n_decoded": 999}}] if self.path == "/slots" else {}
        self._send(body)

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self._send({"choices": [{"message": {"role": "assistant", "content": "Hi."}}],
                    "usage": {"completion_tokens": 3}, "timings": {"predicted_n": 3, "predicted_per_second": 42.5}})

    def _send(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def test_llama_server_tells_how_much_it_wrote(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlamaServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(llm, "SERVER", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setattr(llm, "BACKEND", "llama-server")
    monkeypatch.setattr(llm, "_ensure_server", lambda: None)
    monkeypatch.setattr(llm, "_state", {"loading": False, "ready": True, "error": ""})
    ended = []
    monkeypatch.setattr(eta, "call_end", lambda written=None, per_second=None: ended.append((written, per_second)))
    try:
        FakeLlamaServer.decoded = 136
        assert llm.decoded() == 136  # only the slot that is working
        assert llm.chat([{"role": "user", "content": "hi"}]).message.content == "Hi."
        assert ended == [(3, 42.5)]
        monkeypatch.setattr(llm, "SERVER", "http://127.0.0.1:9")  # nothing there: no number, no error
        assert llm.decoded() is None
    finally:
        server.shutdown()


def test_the_page_gets_the_estimate_while_the_request_runs(base, model, monkeypatch):
    a = app_module.App(base, model=None)
    model(reply(text="Downloads has a few files."))
    gate = threading.Event()
    real = agent.Session.run
    monkeypatch.setattr(agent.Session, "run", lambda self, text, progress=None: (gate.wait(5), real(self, text))[1])
    a.start("what is in downloads? don't change anything")
    eta.plan("part", files=5, later=40)
    st = a.status()
    assert st["running"] and st["estimate"]["total"] >= 40
    gate.set()
    for _ in range(50):
        if not a.status()["running"]:
            break
        time.sleep(0.1)
    st = a.status()
    assert not st["running"] and st["estimate"] is None


def test_two_parts_at_once_are_learned_as_one_call(clock, monkeypatch):
    """Parts at once (parallel.py): both calls overlap; what they wrote, and how fast together, is learned when
    the second one ends."""
    learned = []
    monkeypatch.setattr(eta, "_learn_call", lambda what, files, written, speed: learned.append((files, written, speed)))
    eta.begin()
    eta.plan("part", files=80)
    eta.call_begin()
    eta.call_begin()
    eta.call_end(1500, 19.0)
    assert learned == [] and eta._job["call"] is not None  # the other part still writes: the bar keeps following it
    eta.call_end(1400, 18.0)
    assert learned == [(80, 2900, 37.0)] and eta._job["call"] is None
    eta.end()


def test_slots_next_token_is_read_as_a_list_or_an_object():
    assert llm._n_decoded([{"n_decoded": 12}]) == 12 and llm._n_decoded({"n_decoded": 7}) == 7
    assert llm._n_decoded([]) == 0 and llm._n_decoded(None) == 0 and llm._n_decoded("x") == 0
