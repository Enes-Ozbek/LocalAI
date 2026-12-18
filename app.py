"""The assistant in a window: a small page served on this PC only, shown in the app's own window.

    python app.py                    # works on your real folders (nothing changes until you press Apply)
    python app.py --base sandbox     # 'Downloads' means sandbox/Downloads: safe for testing
    python app.py --browser          # the page in your browser instead of a window of its own

Same flow as cli.py: type a request, read the explanation and the preview, untick what you don't want,
press Apply. 'Undo last run' reverses the last applied changes. Closing the window quits the app and stops the
model. In the browser, closing the page's last tab does the same (a reload doesn't). Ctrl+C here quits too.
Search requests ('find my CV') list files; the ones you tick can then be deleted or moved the same way.
"""

import argparse
import base64
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from assistant import agent, eta, executor, gpu, history, llm, safety, scanner

PAGE = Path(__file__).resolve().parent / "assistant" / "app.html"
ICON = PAGE.with_name("icon.ico")
LOGO = PAGE.with_name("logo.svg")  # the app's logo; icon.ico is made from it
DATA = Path.home() / ".local-assistant"  # the window's saved settings, and the log when there is no console
MAX_LISTED = 2000  # files of the folder sent to the page for the After window
VERSION = 10       # the page checks it: an app started before an update serves the new page with old code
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
        self.entry = None  # its entry in the history, so Apply can add what really changed
        self.found = []   # the latest search results: the page refers to them by number only
        self.places = []  # the app folders of the latest cleanup, by row: [where it is, where the quarantine put it]
        self.progress = ""
        self.lock = threading.Lock()  # one model request or file change at a time
        self.changing = threading.Lock()  # held while files change: quitting waits for it, not for the model
        self.tabs = None    # browser mode: the tabs showing the page, so closing the last one quits (Tabs)
        self.window = None  # window mode: the app's own window, so a second start can bring it to the front
        self.job = None   # the latest request: it runs in the background and the page follows it with status()
        self.session = agent.Session(base, model)  # remembers the conversation: 'how many files are there now?'

    def info(self) -> dict:
        return {"version": VERSION, "model": llm.label(self.model), "backend": llm.BACKEND, "base": str(self.base),
                "sandbox": self.base.name.lower() == "sandbox", "window": self.window is not None,
                "status": self.status(), "runtime": llm.status(),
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
        estimate = eta.status(runtime["loading"], llm.decoded()) if running else None  # loading is shown on its own
        return {"id": job["id"], "text": job["text"], "running": running, "progress": progress,
                "seconds": round(time.time() - job["started"]), "result": job["result"], "runtime": runtime,
                "estimate": None if runtime["loading"] else estimate}

    def busy_text(self) -> str:
        job = self.job
        return f"Still working on “{job['text']}”. Wait for it to finish." if job and job["result"] is None \
            else "Still busy with the previous change. Try again in a moment."

    def tab(self, body: dict) -> dict:
        """A browser tab showing the page checks in, or says goodbye as it closes (see Tabs)."""
        if self.tabs is not None and body.get("id"):
            self.tabs.check_in(body["id"], bool(body.get("closing")))
        return {}

    def show(self) -> bool:
        """Brings the app's window to the front. False when the page is in the browser instead."""
        win = self.window
        if win is None:
            return False
        try:
            win.restore()
            win.show()
            win.on_top = True   # Windows won't let another program take the focus, but a window on top comes forward
            win.on_top = False
        except Exception:  # the window is closing
            pass
        return True

    def run(self, text: str) -> dict:
        self.progress = ""
        started = time.time()
        r = self.session.run(text, progress=self._progress)
        self.last = r if r.kind in ("proposal", "cleanup") else None
        self.entry = self._remember(text, r, started)
        self.found = r.matches if r.kind == "search" else []
        if r.kind == "cleanup":  # rows in the order the page numbers them: the plan's steps, then the held-back ones
            self.places = [[Path(s["src"]), None] for s in r.steps] + \
                          [[r.folder / str(b.get("folder", "")), None] for b in r.blocked]
        return self._result(r) | {"matches": [{"i": i, **{k: m[k] for k in ("name", "where", "size_kb", "modified",
                                                                         "why", "snippet")}}
                                              for i, m in enumerate(self.found)]}

    def _remember(self, text: str, r, started: float, picked: bool = False) -> int:
        """Writes the request to the history: what kind it was, where, how long it took and what it planned.
        picked: a plan for search results the user ticked, which can't be sent again as a request."""
        details = {"picked": True} if picked else {}
        if r.kind == "proposal":
            kind = "organize" if r.steps else "answer"
            if r.steps:
                details["planned"] = self._count(r.steps)
        elif r.kind == "cleanup":
            kind = "cleanup"
            if r.steps:
                details["planned"] = {"app_folders": len(r.steps), "app_kb": sum(s["size_kb"] for s in r.steps)}
        elif r.kind == "search":
            kind, details["found"] = "search", len(r.matches)
        elif r.tools or r.by_code:
            kind = "question"
        else:
            kind = {"explain": "answer", "ask": "asked", "refuse": "refused"}.get(r.kind, "error")
        folder = self._show(r.folder) if r.folder and r.kind != "cleanup" else ""
        try:
            return history.add(text, kind, started, time.time() - started, folder, **details)
        except OSError as e:  # the history is a nice-to-have: never lose an answer over it
            print(f"Couldn't save the history: {e}")
            return None

    @staticmethod
    def _count(steps: list) -> dict:
        """Moves, renames and deletes in a list of steps, and the size of the files that go to the Recycle Bin."""
        n = {"moved": 0, "renamed": 0, "deleted": 0, "deleted_kb": 0}
        for s in steps:
            if s["op"] == "recycle":
                n["deleted"] += 1
                try:
                    n["deleted_kb"] += Path(s["src"]).stat().st_size / 1024
                except OSError:
                    pass
            elif Path(s["dst"]).parent == Path(s["src"]).parent:
                n["renamed"] += 1
            else:
                n["moved"] += 1
        n["deleted_kb"] = round(n["deleted_kb"])
        return n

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
        label = "Delete the files I picked" if action == "delete" else f"Move the files I picked to {to}"
        self.entry = self._remember(label, r, time.time(), picked=True)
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
        entry, started = self.entry, time.time()
        if kind == "cleanup":
            log, failed = executor.apply_cleanup(steps)
            moved_to = {d["src"]: Path(d["dst"]) for d in json.loads(Path(log).read_text(encoding="utf-8"))}
            for place in self.places:  # so Open folder still finds a folder that went to the quarantine
                place[1] = moved_to.get(str(place[0]), place[1])
            gone = {f for f, _ in failed}
            done = [s for s in steps if s["folder"] not in gone]
            self._applied(entry, log, started, app_folders=len(done), app_kb=sum(s["size_kb"] for s in done),
                          failed=len(failed))
            return {"cleanup": True, "moved": len(done), "freed_kb": sum(s["size_kb"] for s in done),
                    "failed": [{"folder": f, "why": w} for f, w in failed], "log": str(log),
                    "quarantine_days": executor.QUARANTINE_DAYS}
        counted = self._count(steps)  # before: the deleted files' sizes can't be read once they are gone
        log = executor.apply(steps)
        self._applied(entry, log, started, **counted)
        moved = sum(s["op"] == "move" for s in steps)
        return {"folder": self._show(folder), "moved": moved, "recycled": len(steps) - moved, "log": str(log)}

    @staticmethod
    def _applied(entry, log, started: float, **done):
        if entry is None:
            return
        try:
            history.applied(entry, log, time.time() - started, **done)
        except OSError as e:
            print(f"Couldn't save the history: {e}")

    def undo(self) -> dict:
        log = executor.last_log()
        message = executor.undo_last()
        if log is not None:
            try:
                history.undone(log)
            except OSError as e:
                print(f"Couldn't save the history: {e}")
        return {"message": message}

    @staticmethod
    def past() -> dict:
        """Past requests for the History page, newest first, and what the applied ones did in all."""
        items = history.entries()
        return {"entries": items, "totals": history.totals(items)}

    @staticmethod
    def clear_past() -> dict:
        history.clear()
        return {"ok": True}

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


class Tabs:
    """The browser tabs showing the page. The app quits when the last one closes: each tab checks in when it
    opens and every 20 s, and says goodbye when it closes. A reload says goodbye and checks in again at once, so
    the app waits GRACE seconds before it believes a goodbye. A tab not heard from for SILENT seconds is gone
    (the browser crashed or was killed); browsers let a hidden tab's timer run only once a minute, hence 3 min."""
    GRACE, SILENT, MAX = 15, 180, 50

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.seen = {}           # tab id -> when it last checked in
        self.closed_at = None    # when the last tab said goodbye
        self.ever = False        # quit only after a tab has been open: the browser may take a while to start
        self.lock = threading.Lock()

    def check_in(self, tab: str, closing: bool = False):
        with self.lock:
            tab = str(tab)[:40]
            if closing:
                self.seen.pop(tab, None)
                if not self.seen:
                    self.closed_at = self.clock()
            elif tab in self.seen or len(self.seen) < self.MAX:
                self.seen[tab] = self.clock()
                self.ever, self.closed_at = True, None

    def all_closed(self) -> bool:
        with self.lock:
            now = self.clock()
            for tab, t in list(self.seen.items()):
                if now - t > self.SILENT:
                    del self.seen[tab]
                    if not self.seen:
                        self.closed_at = now - self.GRACE
            return self.ever and not self.seen and self.closed_at is not None and now - self.closed_at >= self.GRACE


def quit_when_tabs_close(tabs: Tabs, server, every: float = 2):
    while not tabs.all_closed():
        time.sleep(every)
    print("The page was closed: quitting.")
    server.shutdown()  # serve_forever() returns, and main() stops the model


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        """A page that goes away mid-request (the window closing, a reload) is normal: don't log it as an error."""
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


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
              "/api/progress": lambda body: app.status(), "/api/tab": lambda body: app.tab(body),
              "/api/history": lambda body: app.past(), "/api/history_clear": lambda body: app.clear_past()}

    def call(path, body):
        try:
            return routes[path](body)
        except Exception as e:  # show the error in the page instead of a broken connection
            return {"error": f"{type(e).__name__}: {e}"}

    logo = "data:image/svg+xml;base64," + base64.b64encode(LOGO.read_bytes()).decode("ascii")  # inline: no extra route

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Host") in hosts and self.path == "/show":  # opened a second time: show this one
                return self._send(200, (b"window" if app.show() else b"browser"), "text/plain")
            if self.headers.get("Host") not in hosts or self.path != "/":
                return self._send(404, b"Not found", "text/plain")
            page = PAGE.read_text(encoding="utf-8").replace("__TOKEN__", TOKEN).replace("__LOGO__", logo)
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
            elif self.path in ("/api/info", "/api/progress", "/api/run", "/api/tab", "/api/history"):  # run starts in the background
                out = call(self.path, body)
            elif not app.lock.acquire(blocking=False):  # one model request or file change at a time
                out = {"error": app.busy_text(), "busy": True}
            else:
                try:
                    with app.changing:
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


def open_window(app: App, url: str) -> bool:
    """Shows the page in the app's own window until it is closed. It uses Edge WebView2 (part of Windows 10 and
    11) through pywebview. False when there is no such window here: then the page opens in the browser."""
    try:
        import webview
    except ImportError:
        return False
    engine = []

    def check(renderer):  # the old Internet Explorer engine can't show the page: use the browser then
        engine.append(renderer)
        return renderer == "edgechromium"

    try:
        win = webview.create_window("Folder Assistant", url, width=1180, height=820, min_size=(720, 520),
                                    text_select=True, background_color=_window_colour())
        win.events.initialized += check
        app.window = win
        DATA.mkdir(parents=True, exist_ok=True)
        # not private: the window keeps the light/dark choice; its data stays in ~/.local-assistant/window
        webview.start(private_mode=False, storage_path=str(DATA / "window"),
                      icon=str(ICON) if ICON.exists() else None)
    except Exception as e:
        print(f"The app window couldn't open ({type(e).__name__}: {e}). Using the browser instead.")
        return False
    finally:
        app.window = None
    return engine == ["edgechromium"]


def _window_colour() -> str:
    """The page's background in Windows' light or dark mode, so the window doesn't flash white while it loads."""
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                if winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0:
                    return "#202020"
        except OSError:
            pass
    return "#F3F3F3"


def already_running(url: str, show: bool):
    """The app was opened a second time: bring the running one forward (its window, or a tab in the browser)."""
    print(f"The app is already running: {url}")
    if not show:
        return
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # localhost: never via a proxy
        if opener.open(url + "show", timeout=5).read() == b"window":
            return
    except OSError:
        pass
    webbrowser.open(url)


def _log_without_console():
    """Started with pythonw.exe (the shortcut, Folder Assistant.bat) there is no console: print() goes nowhere and
    errors would vanish. Keep them in ~/.local-assistant/app.log instead."""
    if sys.stdout is None or sys.stderr is None:
        DATA.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(DATA / "app.log", "w", encoding="utf-8", buffering=1)
        return True
    return False


def _tell(text: str):
    """A message box, for errors no one would see without a console."""
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "Folder Assistant", 0x10)


def main():
    no_console = _log_without_console()
    try:
        serve()
    except Exception as e:
        if not no_console:
            raise
        import traceback
        traceback.print_exc()
        _tell(f"Folder Assistant stopped: {type(e).__name__}: {e}\n\nDetails are in {DATA / 'app.log'}")


def serve():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=str(Path.home()), help="where folder names are looked up")
    ap.add_argument("--model", default=llm.MODEL)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--browser", action="store_true", help="show the page in the browser, not in a window of its own")
    ap.add_argument("--no-browser", action="store_true",
                    help="open no window or browser, and keep running until Ctrl+C (for tests and checks)")
    args = ap.parse_args()
    url = f"http://127.0.0.1:{args.port}/"
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", args.port)) == 0:  # started twice: show the one that is already running
            return already_running(url, not args.no_browser)
    # settings that fit the graphics card: how many files the model sees at once, and its context
    gpu.setup(llm.LLAMA_SERVER if llm.BACKEND == "llama-server" else None)
    app = App(Path(args.base).resolve(), args.model)
    server = Server(("127.0.0.1", args.port), handler(app, args.port))
    print(f"Model: {llm.label(args.model)}   Folders under: {app.base}\nGPU: {gpu.describe()}\n"
          f"Open {url}   (Ctrl+C to quit)")
    # The model runs only while the app does: it starts now (nothing has to start with Windows) and stops on exit.
    threading.Thread(target=llm.start, daemon=True).start()
    # app folders removed by a leftover cleanup more than QUARANTINE_DAYS ago are deleted for good now
    threading.Thread(target=executor.empty_quarantine, args=(executor.QUARANTINE_DAYS,), daemon=True).start()
    try:
        if args.no_browser:
            server.serve_forever()
            return
        if not args.browser:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            if open_window(app, url):
                return  # the window was closed: quit
            server.shutdown()  # no window here: serve the browser from this thread instead
        app.tabs = Tabs()
        threading.Thread(target=quit_when_tabs_close, args=(app.tabs, server), daemon=True).start()
        webbrowser.open(url)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        # an Apply or Undo still moving files finishes first; a model request is simply dropped
        if app.changing.acquire(timeout=300):
            app.changing.release()
        llm.stop()  # also done when the console window is closed instead (see llm._stop_on_window_close)


if __name__ == "__main__":
    main()
