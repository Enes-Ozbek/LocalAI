"""Parts of a big folder at once: how many (parallel.py) and how the agent runs them (agent.py)."""

import json
import threading
import time

from assistant import agent, gpu, llm, parallel, scanner
from conftest import reply


def test_one_more_part_at_once_must_be_clearly_faster():
    # the RX 5600 XT: 2 at once nearly as fast as 1, the 3rd adds nothing
    assert parallel.measure(4, {1: 20.0, 2: 23.0, 3: 34.0, 4: 40.0}.get) == (2, {1: 20.0, 2: 23.0, 3: 34.0})
    assert parallel.measure(4, {1: 20.0, 2: 21.0, 3: 22.0, 4: 23.0}.get)[0] == 4   # a big card keeps gaining
    assert parallel.measure(2, {1: 20.0, 2: 38.0}.get)[0] == 1                    # 5% isn't worth it
    assert parallel.measure(1, {1: 20.0}.get) == (1, {1: 20.0})


def test_parts_at_once_is_measured_once_and_saved_when_set_to_auto(tmp_path, monkeypatch):
    monkeypatch.setenv("PARALLEL_PARTS", "auto")
    monkeypatch.setattr(parallel, "FILE", tmp_path / "parallel.json")
    monkeypatch.setattr(llm, "BACKEND", "llama-server")
    monkeypatch.setattr(llm, "_ensure_server", lambda: None)
    timed = []
    monkeypatch.setattr(parallel, "_timed", lambda n: timed.append(n) or {1: 20.0, 2: 22.0}[n])
    said = []
    assert parallel.parts(said.append) == 2 and timed == [1, 2] and "once" in said[0]
    assert parallel.parts() == 2 and timed == [1, 2]  # saved: not timed again
    assert json.loads(parallel.FILE.read_text())["seconds"] == {"1": 20.0, "2": 22.0}
    gpu.use(gpu.HUGE)  # another setup (a new card): timed again, up to its most
    monkeypatch.setattr(parallel, "_timed", lambda n: timed.append(n) or 20.0)
    assert parallel.parts() == 4 and timed[2:] == [1, 2, 3, 4]


def test_parts_at_once_are_off_unless_set(monkeypatch):
    monkeypatch.setattr(llm, "BACKEND", "llama-server")
    monkeypatch.setattr(parallel, "_timed", lambda n: 1 / 0)  # never measured
    assert parallel.parts() == 1 and not parallel.wanted()
    monkeypatch.setenv("PARALLEL_PARTS", "3")
    assert parallel.parts() == 2 and parallel.wanted()  # the 6 GB setup has room for 2 at most
    monkeypatch.setenv("PARALLEL_PARTS", "auto")
    monkeypatch.setattr(llm, "BACKEND", "ollama")
    assert parallel.parts() == 1
    gpu.use(gpu.SAFE)
    monkeypatch.setattr(llm, "BACKEND", "llama-server")
    assert parallel.parts() == 1  # no room for two: not even measured


def test_part_one_goes_alone_then_parts_go_in_rounds():
    assert agent._rounds(5, 2) == [[0], [1, 2], [3, 4]]
    assert agent._rounds(4, 3) == [[0], [1, 2, 3]]
    assert agent._rounds(3, 1) == [[0], [1], [2]]
    assert agent._rounds(1, 2) == [[0]]


def test_folder_names_that_differ_only_a_little_are_one_folder():
    assert agent._same_folder("Invoices", "invoice") and agent._same_folder("Old Photos", "old_photos")
    assert not agent._same_folder("Bills", "Bill Gates") and not agent._same_folder("Bus", "Bu")


def test_two_parts_at_once_see_the_folders_of_part_one_and_share_names(base, monkeypatch):
    monkeypatch.setenv("PARALLEL_PARTS", "2")
    files = [p.name for p in scanner.files_in(base / "Archive")]
    parts = [files[i:i + scanner.MAX_FILES] for i in range(0, len(files), scanner.MAX_FILES)]
    assert len(parts) == 4
    names = {0: "Invoices", 1: "invoice", 2: "Photos/2024", 3: "photo"}  # what each part calls its folder
    seen, running, most = {}, [0], [0]
    lock = threading.Lock()

    def chat(messages, **kw):
        if messages[-1]["role"] == "user":
            return reply("inspect_folder", folder="Archive")
        facts = json.loads(messages[-1]["content"])
        k = next(i for i, p in enumerate(parts) if p[0] == facts["files"][0]["file"])
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        time.sleep(0.2)  # long enough for the other part of the round to start
        with lock:
            running[0] -= 1
        seen[k] = facts["subfolders"]
        return reply("propose_changes", f"Part {k + 1} text.",
                     changes=[{"file": parts[k][0], "action": "move", "to_folder": names[k], "reason": "x"}])
    monkeypatch.setattr(llm, "chat", chat)
    said = []
    r = agent.run("organize the archive folder", base, progress=said.append)
    assert r.kind == "proposal" and most[0] == 2  # parts 2+3 together, then part 4
    assert "Invoices" in seen[1] and "Invoices" in seen[2] and "Photos" not in seen[2]
    assert "Photos" in seen[3]  # the round before made it
    moved = {s["src"].replace("\\", "/").rsplit("/", 1)[-1]: s["dst"].replace("\\", "/") for s in r.steps}
    assert moved[parts[1][0]].endswith(f"Archive/Invoices/{parts[1][0]}")      # 'invoice' -> 'Invoices'
    assert moved[parts[3][0]].endswith(f"Archive/Photos/{parts[3][0]}")        # 'photo' -> 'Photos'
    assert moved[parts[2][0]].endswith(f"Archive/Photos/2024/{parts[2][0]}")
    assert r.text.index("Part 1:") < r.text.index("Part 2:") < r.text.index("Part 3:") < r.text.index("Part 4:")
    assert any("parts 2 and 3 of 4" in s for s in said)
