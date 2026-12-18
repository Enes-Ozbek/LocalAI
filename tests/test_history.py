"""The History page: each request is saved with when, how long and what it planned; Apply adds what really
changed and Undo marks it undone, with a scripted model."""

from pathlib import Path

import app as app_module
from assistant import history
from conftest import reply
from test_leftovers import items


def organise(model):
    model(reply("inspect_folder", folder="Downloads/New folder1"),
          reply("propose_changes", "Notes, a bill and an installer.", changes=[
              {"file": "Lecture_07.pdf", "action": "move", "to_folder": "Schoolwork", "reason": "lecture notes"},
              {"file": "hw2_solution.pdf", "action": "rename", "new_name": "MATH201_hw2.pdf", "reason": "homework"},
              {"file": "SteamSetup.exe", "action": "delete", "reason": "old installer"}]))


def test_a_plan_is_saved_and_apply_adds_what_changed(base, model):
    organise(model)
    a = app_module.App(base, model=None)
    out = a.run("organise downloads/new folder1")
    [e] = a.past()["entries"]
    assert e["kind"] == "organize" and e["status"] == "planned" and e["folder"] == str(Path("Downloads/New folder1"))
    assert e["text"] == "organise downloads/new folder1" and e["seconds"] >= 0 and e["at"] > 0
    assert e["planned"] | {"deleted_kb": 0} == {"moved": 1, "renamed": 1, "deleted": 1, "deleted_kb": 0}
    size_kb = round((base / "Downloads/New folder1/SteamSetup.exe").stat().st_size / 1024)
    a.apply([s["i"] for s in out["steps"] if s["action"] != "rename"])  # the rename is unticked
    [e] = a.past()["entries"]
    assert e["status"] == "applied" and e["done"] == {"moved": 1, "renamed": 0, "deleted": 1, "deleted_kb": size_kb}
    assert e["log"].endswith(".json") and e["apply_seconds"] >= 0
    t = a.past()["totals"]
    assert (t["runs"], t["moved"], t["renamed"], t["deleted"], t["deleted_kb"]) == (1, 1, 0, 1, size_kb)


def test_undo_marks_the_run_undone_and_it_stops_counting(base, model):
    organise(model)
    a = app_module.App(base, model=None)
    out = a.run("organise downloads/new folder1")
    a.apply([s["i"] for s in out["steps"]])
    a.undo()
    [e] = a.past()["entries"]
    assert e["status"] == "undone" and a.past()["totals"]["runs"] == 0 and a.past()["totals"]["moved"] == 0
    a.undo()  # nothing left to undo: nothing else changes
    assert a.past()["entries"][0]["status"] == "undone"


def test_searches_questions_and_picked_files_are_saved_newest_first(base):
    a = app_module.App(base, model=None)
    found = a.run("find my cv")
    a.act([m["i"] for m in found["matches"]], "delete", "")
    a.run("how many files are in downloads?")
    question, picked, search = a.past()["entries"]
    assert (search["kind"], search["found"]) == ("search", len(found["matches"]))
    assert question["kind"] == "question" and question["status"] == "done"
    assert picked["kind"] == "organize" and picked["planned"]["deleted"] >= 1
    assert picked["status"] == "planned" and picked["picked"] and picked["text"] == "Delete the files I picked"


def test_a_cleanup_saves_the_app_folders_and_their_size(base, model):
    model(items(("AppData/Local/Docker", "leftover", "Docker", "not installed"),
                ("AppData/Roaming/discord", "cache", "Discord", "cache")))
    a = app_module.App(base, model=None)
    out = a.run("find leftovers of apps I uninstalled")
    a.apply([s["i"] for s in out["steps"]])
    [e] = a.past()["entries"]
    kb = sum(s["size_kb"] for s in out["steps"])
    assert e["kind"] == "cleanup" and e["status"] == "applied" and e["done"] == {"app_folders": 2, "app_kb": kb, "failed": 0}
    assert a.past()["totals"]["app_folders"] == 2 and a.past()["totals"]["app_kb"] == kb


def test_clear_and_a_broken_file_start_an_empty_history(base):
    a = app_module.App(base, model=None)
    a.run("find my cv")
    assert len(a.past()["entries"]) == 1
    a.clear_past()
    assert a.past() == {"entries": [], "totals": history.totals([])}
    history.FILE.write_text("{not json", encoding="utf-8")
    assert history.entries() == []
    a.run("find my cv")  # writes a fresh file over the broken one
    assert len(history.entries()) == 1


def test_only_the_newest_entries_are_kept(monkeypatch):
    monkeypatch.setattr(history, "KEEP", 3)
    for i in range(5):
        history.add(f"request {i}", "answer", 1000 + i, 1)
    assert [e["text"] for e in history.entries()] == ["request 4", "request 3", "request 2"]
    assert history.entries()[0]["id"] == 5
