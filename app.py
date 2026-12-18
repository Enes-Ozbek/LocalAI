"""The assistant in a window: a small page served on this PC only, opened in your browser.

    python app.py                    # works on your real folders (nothing changes until you press Apply)
    python app.py --base sandbox     # 'Downloads' means sandbox/Downloads: safe for testing

Same flow as cli.py: type a request, read the explanation and the preview, untick what you don't want,
press Apply. 'Undo last run' reverses the last applied changes. Press Ctrl+C here to quit.
Search requests ('find my CV') list files; the ones you tick can then be deleted or moved the same way.
"""

import argparse
import json
import os
import secrets
import socket
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from assistant import agent, eta, executor, gpu, llm, safety, scanner

PAGE = Path(__file__).resolve().parent / "assistant" / "app.html"
MAX_LISTED = 2000  # files of the folder sent to the page for the After window
VERSION = 7        # the page checks it: an app started before an update serves the new page with old code
TOKEN = secrets.token_urlsafe(16)  # only the page this app served can call the API
EXAMPLES = [
    ("check files in my downloads/new folder1 and tell me what those are then organise them",
     "Explains the files, then proposes a plan"),
    ("organize downloads but don't delete anything", "Moves and renames only, no deletes"),
    ("what's on my desktop? don't change anything", "Only an explanation, no plan"),
    ("delete all the .tmp files in archive", "A bulk job in a big folder: only those files go to the model"),
    ("find my cv", "Search by name, words inside or meaning"),
    ("how many files are there?", "A question: the model decides where to look, code counts exactly"),
    ("find leftovers of apps I uninstalled", "App folders no installed program owns; kept for 7 days before they go"),
]


class App:
    def __init__(self, base: Path, model: str):
        self.base, self.model = base, model
        self.last = None  # the latest proposal, so Apply runs exactly what was shown
        self.found = []   # the latest search results: the page refers to them by number only
        self.places = []  # the app folders of the latest cleanup, by row: [where it is, where the quarantine put it]
        self.progress = ""
        self.lock = threading.Lock()  # one model request or file change at a time
        self.job = None   # the latest request: it runs in the background and the page follows it with status()
        self.session = agent.Session(base, model)  # remembers the conversation: 'how many files are there now?'

    def info(self) -> dict:
        return {"version": VERSION, "model": llm.label(self.model), "backend": llm.BACKEND, "base": str(self.base),
                "sandbox": self.base.name.lower() == "sandbox", "status": self.status(), "runtime": llm.status(),
                "gpu": gpu.info(),
                "examples": [{"text": t, "hint": h} for t, h in EXAMPLES],
                "quarantine_mb": round(executor.quarantine_size() / 1048576, 1),
                "quarantine_days": executor.QUARANTINE_DAYS}

    def start(self, text: str) -> dict:
        """Starts a request in the background and returns at once. A request already running is not stopped: the
        answer says which one it is, so the page can follow that one (after a reload, or from a second window)."""
        if not text:
            return {"error": "Type a request first."}
        if not self.lock.acquire(blocking=False):
            return {"busy": True, **self.status()}
        job = self.job = {"id": (self.job or {}).get("id", 0) + 1, "text": text, "started": time.time(), "result": None}
        eta.begin()

        def work():
            try:
                out = self.run(text)
            except Exception as e:  # shown in the page instead of a request that never ends
                out = {"error": f"{type(e).__name__}: {e}"}
            finally:
                eta.end()
                self.lock.release()
            job["result"] = out

        threading.Thread(target=work, daemon=True).start()
        return {"started": job["id"], **self.status()}

    def status(self) -> dict:
        """The latest request: still running (with what it is doing and for how long) or its result."""
        job, runtime = self.job, llm.status()
        if job is None:
            return {"id": 0, "running": False, "runtime": runtime}
        progress = self.progress or ("Loading the model on your GPU first. It starts when the app opens and takes "
                                     "a few seconds." if runtime["loading"] else "")
        running = job["result"] is None
        estimate = eta.status(loading=runtime["loading"]) if running else None  # loading is shown on its own
        return {"id": job["id"], "text": job["text"], "running": running, "progress": progress,
                "seconds": round(time.time() - job["started"]), "result": job["result"], "runtime": runtime,
                "estimate": None if runtime["loading"] else estimate}

    def busy_text(self) -> str:
        job = self.job
        return f"Still working on “{job['text']}”. Wait for it to finish." if job and job["result"] is None \
            else "Still busy with the previous change. Try again in a moment."

    def run(self, text: str) -> dict:
        self.progress = ""
        r = self.session.run(text, progress=self._progress)
        self.last = r if r.kind in ("proposal", "cleanup") else None
        self.found = r.matches if r.kind == "search" else []
        if r.kind == "cleanup":  # rows in the order the page numbers them: the plan's steps, then the held-back ones
            self.places = [[Path(s["src"]), None] for s in r.steps] + \
                          [[r.folder / str(b.get("folder", "")), None] for b in r.blocked]
        return self._result(r) | {"matches": [{"i": i, **{k: m[k] for k in ("name", "where", "size_kb", "modified",
                                                                         "why", "snippet")}}
                                              for i, m in enumerate(self.found)]}

    def _progress(self, text: str):
        self.progress = text

    def act(self, selected: list, action: str, to: str) -> dict:
        """A plan for the search results the user ticked: delete them, or move them into one folder."""
        files = [Path(self.found[i]["path"]) for i in sorted(set(selected))
                 if isinstance(i, int) and 0 <= i < len(self.found)]
        files = [p for p in files if p.is_file() and not safety.is_protected(p.parent)]
        if not files:
            return {"error": "No files are selected (or they are gone)."}
        if action == "delete":
            steps = [{"op": "recycle", "src": str(p), "reason": "you picked it in the search results"} for p in files]
            text, folder = f"Delete {len(files)} file(s) you picked: they go to the Recycle Bin.", self.base
        elif action == "move":
            to = (to or "").strip()
            folder = scanner.resolve_folder(to, self.base) if to else None
            if folder is None:
                return {"error": "Type the folder to move them to, for example Documents/CVs."}
            if safety.is_protected(folder) or safety.names_system_folder(to) or folder.is_file():
                return {"error": f"{to} is a protected folder or a file, so I won't move anything there."}
            steps = executor.move_steps(files, folder, f"you picked it in the search results to move to {to}")
            if not steps:
                return {"error": f"The files are already in {to}."}
            new = "" if folder.is_dir() else " (a new folder)"
            text = f"Move {len(steps)} file(s) you picked to {self._show(folder)}{new}."
        else:
            return {"error": f"Unknown action {action!r}."}
        r = agent.Result("proposal", text, folder=folder, steps=steps)
        self.last = r
        return self._result(r, by_path=True)

    def open(self, i) -> dict:
        """Shows one search result in Explorer, selected."""
        if not isinstance(i, int) or not 0 <= i < len(self.found):
            return {"error": "No such search result."}
        path = Path(self.found[i]["path"])
        if not path.exists():
            return {"error": f"{path.name} isn't there any more."}
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            webbrowser.open(path.parent.as_uri())
        return {"ok": True}

    def open_folder(self, row) -> dict:
        """Opens the app folder of one cleanup row in Explorer, so the user can look inside before ticking it.
        After the cleanup a folder that went to the quarantine opens there (and where it was again after Undo).
        Only folders inside the user's folder: the held-back rows carry a name the model wrote."""
        if not isinstance(row, int) or not 0 <= row < len(self.places):
            return {"error": "No such app folder."}
        where, quarantined = self.places[row]
        home = self.base.resolve()
        if not where.resolve().is_relative_to(home) or where.resolve() == home:
            return {"error": "That folder isn't inside your user folder, so I won't open it."}
        path = where if where.is_dir() else quarantined if quarantined and quarantined.is_dir() else None
        if path is None:
            return {"error": f"{where.name} isn't there any more."}
        show_folder(path)
        return {"ok": True, "quarantine": path == quarantined}

    def _result(self, r, by_path: bool = False) -> dict:
        if r.kind == "cleanup":
            return self._cleanup(r)
        copies = self._copies(r) if r.kind == "proposal" and not by_path else {}
        return {"kind": r.kind, "text": r.text, "seconds": r.seconds, "question": bool(r.tools or r.by_code),
                "folder": self._show(r.folder) if r.folder else "", "picked": by_path,
                "here": self._contents(r.folder) if r.kind == "proposal" else None,
                "steps": [self._step(i, s, r.folder, self.base if by_path else None, copies)
                          for i, s in enumerate(r.steps)],
                "blocked": [{"file": b.get("file", ""), "action": b.get("action", ""), "why": b["blocked"]}
                            for b in r.blocked]}

    @staticmethod
    def _copies(r) -> dict:
        """{path: name of the original} for the files the plan sends to the Recycle Bin that are exact copies of
        a file that stays, so the page can group them as copies and say of what."""
        gone = {Path(s["src"]) for s in r.steps if s["op"] == "recycle"}
        if not gone or r.folder is None or not r.folder.is_dir():
            return {}
        names = {p.name.lower() for p in gone}
        return {p: original for p, original in scanner.find_duplicates(scanner.files_in(r.folder)).items()
                if p in gone and original.lower() not in names}

    @staticmethod
    def _cleanup(r) -> dict:
        """A leftover cleanup: one row per app folder, grouped on the page by what the model said it is."""
        keys = ("folder", "verdict", "app", "reason", "size_kb", "last_change_days", "checked", "look")
        return {"kind": "cleanup", "text": r.text, "seconds": r.seconds, "question": False, "folder": "",
                "picked": False, "here": None, "quarantine_days": executor.QUARANTINE_DAYS,
                "steps": [{"i": i, **{k: s[k] for k in keys}} for i, s in enumerate(r.steps)],
                "blocked": [{"file": b.get("folder", ""), "action": b.get("verdict", ""), "why": b["blocked"],
                             "app": b.get("app", ""), "reason": b.get("reason", "")} for b in r.blocked]}

    @staticmethod
    def _contents(folder: Path) -> dict:
        """What the folder holds now, so the page can draw it as it will be after the plan."""
        if folder is None or not folder.is_dir():
            return {"files": [], "folders": [], "exists": False}
        return {"files": [p.name for p in scanner.files_in(folder)[:MAX_LISTED]],
                "folders": scanner.subfolders_of(folder), "exists": True}

    def apply(self, selected: list) -> dict:
        if self.last is None:
            return {"error": "There is no plan to apply. Send a request first."}
        chosen = set(selected)  # row numbers only: the steps themselves come from the plan kept here
        steps = [s for i, s in enumerate(self.last.steps) if i in chosen]
        if not steps:
            return {"error": "No changes are selected."}
        folder, kind, self.last = self.last.folder, self.last.kind, None  # a plan is applied at most once
        if kind == "cleanup":
            log, failed = executor.apply_cleanup(steps)
            moved_to = {d["src"]: Path(d["dst"]) for d in json.loads(Path(log).read_text(encoding="utf-8"))}
            for place in self.places:  # so Open folder still finds a folder that went to the quarantine
                place[1] = moved_to.get(str(place[0]), place[1])
            gone = {f for f, _ in failed}
            done = [s for s in steps if s["folder"] not in gone]
            return {"cleanup": True, "moved": len(done), "freed_kb": sum(s["size_kb"] for s in done),
                    "failed": [{"folder": f, "why": w} for f, w in failed], "log": str(log),
                    "quarantine_days": executor.QUARANTINE_DAYS}
        log = executor.apply(steps)
        moved = sum(s["op"] == "move" for s in steps)
        return {"folder": self._show(folder), "moved": moved, "recycled": len(steps) - moved, "log": str(log)}

    def undo(self) -> dict:
        return {"message": executor.undo_last()}

    def empty(self) -> dict:
        """Empty now: the quarantined app folders are deleted for good (Undo can't bring them back after this)."""
        runs, freed = executor.empty_quarantine()
        return {"runs": runs, "freed_mb": round(freed / 1048576, 1)}

    def _show(self, folder: Path) -> str:
        try:
            return str(folder.relative_to(self.base)) if folder != self.base else folder.name
        except ValueError:
            return str(folder)

    @staticmethod
    def _step(i: int, s: dict, folder: Path, base: Path = None, copies: dict = None) -> dict:
        """base: show where each file comes from (search results come from many folders). copies: the exact
        copies among the deletes, {path: name of the file it copies}."""
        src = Path(s["src"])
        name = str(src.relative_to(base)) if base and src.is_relative_to(base) else str(src) if base else src.name
        # for the After window: the file's own name, whether it is in the folder now, and where it ends up in it
        where = {"name": src.name, "from_here": src.parent == folder, "to_dir": None, "new_name": src.name}
        if s["op"] == "recycle":
            copy_of = {"copy_of": copies[src]} if copies and src in copies else {}
            return {"i": i, "action": "delete", "file": name, "target": "Recycle Bin", "reason": s["reason"]} | where | copy_of
        dst = Path(s["dst"])
        if dst.parent.is_relative_to(folder):  # None: it leaves the folder
            where["to_dir"] = "" if dst.parent == folder else dst.parent.relative_to(folder).as_posix()
        where["new_name"] = dst.name
        renamed = dst.name != src.name
        action = "rename" if dst.parent == src.parent else ("move+rename" if renamed else "move")
        if base:
            target = dst.relative_to(base) if dst.is_relative_to(base) else dst
        else:
            target = dst.relative_to(folder) if dst.is_relative_to(folder) else dst  # full path when it leaves the folder
        return {"i": i, "action": action, "file": name, "target": str(target), "reason": s["reason"]} | where


def show_folder(path: Path):
    """Opens the folder itself in File Explorer, like a double-click (elsewhere: the file browser)."""
    if os.name == "nt":
        os.startfile(str(path))
    else:
        webbrowser.open(path.as_uri())


def handler(app: App, port: int):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    routes = {"/api/info": lambda body: app.info(), "/api/run": lambda body: app.start(body.get("text", "").strip()),
              "/api/apply": lambda body: app.apply(body.get("selected", [])), "/api/undo": lambda body: app.undo(),
              "/api/act": lambda body: app.act(body.get("selected", []), body.get("action", ""), body.get("to", "")),
              "/api/open": lambda body: app.open(body.get("i")),
              "/api/open_folder": lambda body: app.open_folder(body.get("row")), "/api/empty": lambda body: app.empty(),
              "/api/progress": lambda body: app.status()}

    def call(path, body):
        try:
            return routes[path](body)
        except Exception as e:  # show the error in the page instead of a broken connection
            return {"error": f"{type(e).__name__}: {e}"}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Host") not in hosts or self.path != "/":
                return self._send(404, b"Not found", "text/plain")
            page = PAGE.read_text(encoding="utf-8").replace("__TOKEN__", TOKEN)
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

        def do_POST(self):
            # Other websites can't send this header without the token, so they can't reach the API.
            if self.headers.get("Host") not in hosts or self.headers.get("X-Token") != TOKEN \
                    or self.path not in routes:
                return self._send(403, b"Forbidden", "text/plain")
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                out = {"error": "The page sent something the app can't read. Reload the page."}
            elif self.path in ("/api/info", "/api/progress", "/api/run"):  # run starts in the background by itself
                out = call(self.path, body)
            elif not app.lock.acquire(blocking=False):  # one model request or file change at a time
                out = {"error": app.busy_text(), "busy": True}
            else:
                try:
                    out = call(self.path, body)
                finally:
                    app.lock.release()
            self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json")

        def _send(self, code, data, kind):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):  # keep the terminal quiet
            pass

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=str(Path.home()), help="where folder names are looked up")
    ap.add_argument("--model", default=llm.MODEL)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="don't open the page automatically")
    args = ap.parse_args()
    url = f"http://127.0.0.1:{args.port}/"
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", args.port)) == 0:  # started twice: show the one that is already running
            print(f"The app is already running: {url}")
            if not args.no_browser:
                webbrowser.open(url)
            return
    # settings that fit the graphics card: how many files the model sees at once, and its context
    gpu.setup(llm.LLAMA_SERVER if llm.BACKEND == "llama-server" else None)
    app = App(Path(args.base).resolve(), args.model)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler(app, args.port))
    print(f"Model: {llm.label(args.model)}   Folders under: {app.base}\nGPU: {gpu.describe()}\n"
          f"Open {url}   (Ctrl+C to quit)")
    # The model runs only while the app does: it starts now (nothing has to start with Windows) and stops on exit.
    threading.Thread(target=llm.start, daemon=True).start()
    # app folders removed by a leftover cleanup more than QUARANTINE_DAYS ago are deleted for good now
    threading.Thread(target=executor.empty_quarantine, args=(executor.QUARANTINE_DAYS,), daemon=True).start()
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        llm.stop()  # also done when the window is closed instead (see llm._stop_on_window_close)


if __name__ == "__main__":
    main()
