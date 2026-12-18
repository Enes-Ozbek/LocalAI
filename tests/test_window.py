"""Closing the app's window, or the page's last browser tab, quits the app and stops the model; a reload doesn't.
Opening the app a second time brings the running one forward."""

import json
import socket
import sys
import threading
import urllib.request

import app as app_module


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_the_last_tab_closing_quits_after_a_grace_period():
    clock = Clock()
    tabs = app_module.Tabs(clock)
    assert not tabs.all_closed()  # no tab has opened yet: the browser may still be starting
    tabs.check_in("a")
    tabs.check_in("a", closing=True)
    assert not tabs.all_closed()  # maybe a reload
    clock.now += tabs.GRACE
    assert tabs.all_closed()


def test_a_reload_keeps_the_app_running():
    clock = Clock()
    tabs = app_module.Tabs(clock)
    tabs.check_in("a")
    tabs.check_in("a", closing=True)
    clock.now += 2
    tabs.check_in("b")  # the reloaded page is a new tab id
    clock.now += tabs.GRACE * 3
    tabs.check_in("b")
    assert not tabs.all_closed()


def test_closing_one_of_two_tabs_keeps_the_app_running():
    clock = Clock()
    tabs = app_module.Tabs(clock)
    tabs.check_in("a")
    tabs.check_in("b")
    tabs.check_in("a", closing=True)
    clock.now += tabs.GRACE * 2
    tabs.check_in("b")
    assert not tabs.all_closed()
    tabs.check_in("b", closing=True)
    clock.now += tabs.GRACE
    assert tabs.all_closed()


def test_a_tab_that_stops_checking_in_counts_as_closed():
    clock = Clock()
    tabs = app_module.Tabs(clock)
    tabs.check_in("a")
    clock.now += tabs.SILENT - 1  # a hidden tab checks in only once a minute: still open
    assert not tabs.all_closed()
    clock.now += 2
    assert tabs.all_closed()  # the browser crashed or was killed


def server_for(a):
    server = app_module.ThreadingHTTPServer(("127.0.0.1", 0), app_module.handler(a, 0))
    port = server.server_address[1]
    server.RequestHandlerClass = app_module.handler(a, port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{port}/"


def post(url, path, body, token=app_module.TOKEN):
    req = urllib.request.Request(url + path.lstrip("/"), data=json.dumps(body).encode(),
                                 headers={"X-Token": token} if token else {})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


def test_the_page_checks_in_with_the_token(base):
    a = app_module.App(base, model=None)
    a.tabs = app_module.Tabs()
    server, url = server_for(a)
    try:
        with a.lock:  # also while a request is running
            assert post(url, "/api/tab", {"id": "t1"}) == {}
        assert list(a.tabs.seen) == ["t1"]
        post(url, "/api/tab", {"id": "t1", "closing": True})
        assert a.tabs.seen == {} and a.tabs.closed_at is not None
        try:
            post(url, "/api/tab", {"id": "t2"}, token=None)
            raise AssertionError("no token")
        except urllib.error.HTTPError as e:
            assert e.code == 403
        assert a.tabs.seen == {}
    finally:
        server.shutdown()


class FakeWindow:
    def __init__(self):
        self.calls = []
        self._on_top = False

    def restore(self):
        self.calls.append("restore")

    def show(self):
        self.calls.append("show")

    @property
    def on_top(self):
        return self._on_top

    @on_top.setter
    def on_top(self, value):
        self.calls.append(f"on_top={value}")


def test_opening_the_app_again_brings_its_window_forward(base, monkeypatch):
    opened = []
    monkeypatch.setattr(app_module.webbrowser, "open", opened.append)
    a = app_module.App(base, model=None)
    server, url = server_for(a)
    try:
        app_module.already_running(url, show=True)  # in the browser: open another tab
        assert opened == [url]
        a.window = FakeWindow()
        app_module.already_running(url, show=True)  # in its own window: bring that forward
        assert opened == [url] and a.window.calls == ["restore", "show", "on_top=True", "on_top=False"]
    finally:
        server.shutdown()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run_app(monkeypatch, base, *args):
    """Runs app.serve() with the model, GPU check and quarantine cleanup left out; returns when the app quits."""
    stopped = []
    monkeypatch.setattr(app_module.llm, "start", lambda: None)
    monkeypatch.setattr(app_module.llm, "stop", lambda: stopped.append(True))
    monkeypatch.setattr(app_module.gpu, "setup", lambda *a: None)
    monkeypatch.setattr(app_module.executor, "empty_quarantine", lambda *a: None)
    port = free_port()
    monkeypatch.setattr(sys, "argv", ["app.py", "--base", str(base), "--port", str(port), *args])
    done = threading.Event()
    threading.Thread(target=lambda: (app_module.serve(), done.set()), daemon=True).start()
    return f"http://127.0.0.1:{port}/", done, stopped


def test_closing_the_window_quits_and_stops_the_model(base, monkeypatch):
    shown = threading.Event()
    closed = threading.Event()

    def window(a, url):  # stands in for the real window: open until the user closes it
        shown.set()
        return closed.wait(10)
    monkeypatch.setattr(app_module, "open_window", window)
    url, done, stopped = run_app(monkeypatch, base)
    assert shown.wait(10)
    with urllib.request.urlopen(url) as r:  # the window's page is served while it is open
        assert r.status == 200
    assert not done.is_set() and not stopped
    closed.set()
    assert done.wait(10) and stopped == [True]


def test_without_a_window_the_browser_tab_closing_quits_and_stops_the_model(base, monkeypatch):
    monkeypatch.setattr(app_module, "open_window", lambda a, url: False)  # pywebview isn't installed here
    monkeypatch.setattr(app_module.Tabs, "GRACE", 0.2)
    real_watch = app_module.quit_when_tabs_close
    monkeypatch.setattr(app_module, "quit_when_tabs_close", lambda tabs, server: real_watch(tabs, server, every=0.05))
    tab_opened = threading.Event()
    monkeypatch.setattr(app_module.webbrowser, "open", lambda url: tab_opened.set())
    url, done, stopped = run_app(monkeypatch, base)
    assert tab_opened.wait(10)
    post(url, "/api/tab", {"id": "t1"})
    post(url, "/api/tab", {"id": "t1", "closing": True})
    post(url, "/api/tab", {"id": "t2"})  # a reload
    assert not done.wait(0.5) and not stopped
    post(url, "/api/tab", {"id": "t2", "closing": True})
    assert done.wait(10) and stopped == [True]


def test_without_pywebview_there_is_no_window(base, monkeypatch):
    monkeypatch.setitem(sys.modules, "webview", None)  # import webview fails
    assert app_module.open_window(app_module.App(base, model=None), "http://127.0.0.1:1/") is False


def test_a_page_that_goes_away_mid_request_is_not_logged_as_an_error(base, capsys):
    server = app_module.Server(("127.0.0.1", 0), app_module.handler(app_module.App(base, model=None), 0))
    try:
        for gone in (ConnectionAbortedError(), ConnectionResetError(), BrokenPipeError()):
            try:
                raise gone
            except OSError:
                server.handle_error(None, ("127.0.0.1", 1))
        assert capsys.readouterr().err == ""
        try:
            raise ValueError("a real bug")
        except ValueError:
            server.handle_error(None, ("127.0.0.1", 1))
        assert "a real bug" in capsys.readouterr().err
    finally:
        server.server_close()
