"""The model runs only while the app does: started when the app opens (nothing has to start with Windows), started
again if it was closed, and stopped when the app closes. A small fake server stands in for llama-server and Ollama."""

import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from assistant import gpu, llm, scanner

FAKE = Path(__file__).resolve().parent / "fake_model_server.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def launched(tmp_path, monkeypatch):
    """Points llm at fake llama-server and ollama programs in tmp_path; returns the commands the app launched."""
    for name in ("llama-server.exe", "model.gguf", "ollama.exe"):
        (tmp_path / name).write_text("fake")
    monkeypatch.setattr(llm, "ROOT", tmp_path)  # the server logs go here
    monkeypatch.setattr(llm, "LLAMA_SERVER", tmp_path / "llama-server.exe")
    monkeypatch.setattr(llm, "GGUF", tmp_path / "model.gguf")
    monkeypatch.setattr(llm, "SERVER", f"http://127.0.0.1:{free_port()}")
    monkeypatch.setattr(llm, "OLLAMA", f"http://127.0.0.1:{free_port()}")
    monkeypatch.setenv("OLLAMA_HOST", llm.OLLAMA)
    monkeypatch.setenv("OLLAMA_EXE", str(tmp_path / "ollama.exe"))
    monkeypatch.setattr(llm, "BACKEND", "llama-server")
    monkeypatch.setattr(llm, "_server", None)
    monkeypatch.setattr(llm, "_ollama", None)
    monkeypatch.setattr(llm, "_context_checked", False)
    monkeypatch.setattr(llm, "_spec", {"on": None, "why": ""})
    monkeypatch.setattr(llm, "_state", {"loading": False, "ready": False, "error": ""})
    fakes = {str(tmp_path / "llama-server.exe"), str(tmp_path / "ollama.exe")}
    commands, real = [], subprocess.Popen

    def popen(cmd, **kw):
        if cmd[0] not in fakes:  # taskkill, for example
            return real(cmd, **kw)
        commands.append(cmd)
        return real([sys.executable, str(FAKE), *cmd[1:]], **kw)
    monkeypatch.setattr(subprocess, "Popen", popen)
    yield commands
    started = [p for p in (llm._server, llm._ollama) if p is not None]
    llm.stop()
    for p in started:
        p.wait(10)


def test_the_model_starts_when_the_app_opens_and_only_once(launched):
    first_request = threading.Thread(target=llm.start)  # a request sent while the app is still loading the model
    first_request.start()
    llm.start()
    first_request.join()
    assert len(launched) == 1 and launched[0][1:3] == ["-m", str(llm.GGUF)]
    assert llm.status() == {"loading": False, "ready": True, "error": "", "speedup": False} and llm._server_ready()


def test_a_model_closed_since_is_started_again(launched):
    llm.start()
    llm._server.kill()  # for example in Task Manager
    llm._server.wait(10)
    llm._ensure_server()
    assert len(launched) == 2 and llm._server_ready()


def test_closing_the_app_stops_the_model(launched):
    llm.start()
    proc = llm._server
    llm.stop()
    proc.wait(10)
    assert not llm._server_ready()


def test_a_model_server_already_running_is_used_and_left_running(launched):
    port = llm.SERVER.rsplit(":", 1)[1]
    mine = subprocess.Popen([sys.executable, str(FAKE), "--port", port])
    try:
        for _ in range(100):
            if llm._server_ready():
                break
            time.sleep(0.1)
        llm.start()
        llm.stop()
        assert launched == [] and llm.status()["ready"] and mine.poll() is None
    finally:
        mine.kill()
        mine.wait(10)


def test_ollama_is_started_by_the_app_when_it_is_not_running(launched, monkeypatch):
    monkeypatch.setattr(llm, "BACKEND", "ollama")
    llm.start()
    assert [c[1:] for c in launched] == [["serve"]] and llm._ollama_ready() and llm.status()["ready"]
    proc = llm._ollama
    llm.stop()  # on Windows with taskkill /T, so the model process Ollama starts ends too
    proc.wait(10)
    assert not llm._ollama_ready()


def test_a_model_that_cant_start_is_shown_not_raised(launched, monkeypatch):
    monkeypatch.setattr(llm, "LLAMA_SERVER", llm.ROOT / "missing" / "llama-server.exe")
    llm.start()  # the app still opens
    st = llm.status()
    assert not st["ready"] and not st["loading"] and "not found" in st["error"]
    with pytest.raises(RuntimeError, match="not found"):  # and the request says why
        llm._ensure_server()


def test_a_model_server_that_exits_at_once_is_reported(launched, monkeypatch):
    monkeypatch.setenv("FAKE_SERVER_EXIT", "3")
    llm.start()
    assert "stopped (exit code 3)" in llm.status()["error"] and "llama-server.log" in llm.status()["error"]


def test_a_big_card_starts_the_model_with_the_longer_context(launched):
    gpu.use(gpu.LARGE)
    llm.start()
    cmd = launched[0]
    assert cmd[cmd.index("-c") + 1] == "32768" and llm.status()["ready"]
    assert gpu.active["setup"] == gpu.LARGE and scanner.MAX_FILES == 80


def test_a_model_that_cant_start_with_the_longer_context_starts_with_less(launched, monkeypatch):
    monkeypatch.setenv("FAKE_SERVER_MAX_CONTEXT", "16384")  # for example a card with less free memory than it says
    gpu.use(gpu.LARGE)
    llm.start()
    assert [c[c.index("-c") + 1] for c in launched] == ["32768", "16384"] and llm.status()["ready"]
    assert gpu.active["setup"] == gpu.SMALL and scanner.MAX_FILES == 40 and "32,768" in gpu.active["reason"]


def test_a_6_gb_card_that_cant_hold_more_falls_back_to_8k(launched, monkeypatch):
    monkeypatch.setenv("FAKE_SERVER_MAX_CONTEXT", "8192")
    llm.start()
    assert [c[c.index("-c") + 1] for c in launched] == ["16384", "8192"] and llm.status()["ready"]
    assert gpu.active["setup"] == gpu.SAFE and scanner.MAX_FILES == 40


def fake_gguf(path: Path, nextn: int = None):
    """A GGUF header with a few keys, like Qwen3.5's (nextn_predict_layers is the MTP head)."""
    def text(t):
        b = t.encode()
        return struct.pack("<Q", len(b)) + b
    keys = [text("general.architecture") + struct.pack("<I", 8) + text("qwen35"),
            text("qwen35.attention.recurrent_layers") + struct.pack("<IIQ", 9, 7, 3) + bytes([1, 1, 0]),
            text("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 2) + text("a") + text("b")]
    if nextn is not None:
        keys.insert(2, text("qwen35.nextn_predict_layers") + struct.pack("<II", 4, nextn))
    path.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, len(keys)) + b"".join(keys))


def test_the_mtp_head_is_found_in_the_gguf_header(tmp_path):
    fake_gguf(tmp_path / "with.gguf", nextn=1)
    fake_gguf(tmp_path / "zero.gguf", nextn=0)
    fake_gguf(tmp_path / "without.gguf")
    (tmp_path / "broken.gguf").write_bytes(b"GGUF\x03")
    assert llm.has_mtp(tmp_path / "with.gguf")
    assert not any(llm.has_mtp(tmp_path / f) for f in ("zero.gguf", "without.gguf", "broken.gguf", "missing.gguf"))


def test_a_model_with_an_mtp_head_starts_with_the_speed_up(launched):
    fake_gguf(llm.GGUF, nextn=1)
    llm.start()
    cmd = launched[0]
    assert cmd[cmd.index("--spec-type") + 1] == "draft-mtp" and "--spec-draft-n-max" in cmd
    assert llm.status()["ready"] and llm.status()["speedup"]


def test_a_llama_server_without_mtp_support_starts_without_the_speed_up(launched, monkeypatch):
    fake_gguf(llm.GGUF, nextn=1)
    monkeypatch.setenv("FAKE_SERVER_NO_SPEC", "1")
    llm.start()
    assert ["--spec-type" in c for c in launched] == [True, False]
    assert llm.status()["ready"] and not llm.status()["speedup"]
    assert gpu.active["setup"] == gpu.SMALL  # the context stays: only the speed-up was the problem


def test_llm_spec_off_turns_the_speed_up_off(launched, monkeypatch):
    fake_gguf(llm.GGUF, nextn=1)
    monkeypatch.setattr(llm, "SPEC", "off")
    llm.start()
    assert "--spec-type" not in launched[0] and not llm.status()["speedup"]


def test_a_server_already_running_with_less_context_keeps_the_parts_small(launched):
    gpu.use(gpu.LARGE)
    port = llm.SERVER.rsplit(":", 1)[1]
    mine = subprocess.Popen([sys.executable, str(FAKE), "-c", "8192", "--port", port])  # started by hand
    try:
        for _ in range(100):
            if llm._server_ready():
                break
            time.sleep(0.1)
        llm.start()
        assert launched == [] and gpu.active["setup"] == gpu.SAFE and scanner.MAX_FILES == 40
        assert "8,192 tokens" in gpu.info()["reason"]
    finally:
        mine.kill()
        mine.wait(10)


def test_start_says_loading_before_the_first_check(monkeypatch):
    """The window can ask for the model's state while the first health check still waits (about 2 s on Windows for a
    closed port). It must then hear "loading", not "not loaded yet", or the page stops asking."""
    seen = {}
    monkeypatch.setattr(llm, "_state", {"loading": False, "ready": False, "error": ""})
    monkeypatch.setattr(llm, "BACKEND", "llama-server")
    monkeypatch.setattr(llm, "_ensure_server", lambda: seen.update(llm.status()))
    llm.start()
    assert seen["loading"] and not seen["ready"] and not seen["error"]
