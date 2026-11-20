"""Terminals (a shell on the computer whose files are shown, opened in the folder shown): off unless
node.toml turns them on; in a shared folder only; a real shell in a pseudo-terminal (ConPTY on Windows, a pty
elsewhere); what it prints kept for a page attaching, pushed while one watches; and the hub's WebSocket between the
page and the node."""

import asyncio
import os
import sys
import threading
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from base.hub.server import create_app
from base.node import terminal
from base.node.files import Files, FsError
from base.node.terminal import Terminals, shell_env

WINDOWS = os.name == "nt"
SHELL = os.environ.get("COMSPEC", "cmd.exe") if WINDOWS else "/bin/sh"  # quick to start, and no profile of the user's


def share(tmp_path, **kw) -> Files:
    (tmp_path / "share" / "sub").mkdir(parents=True)
    (tmp_path / "share" / ".ssh").mkdir()
    (tmp_path / "share" / "a.txt").write_text("a\n")
    return Files({"share": str(tmp_path / "share")}, **kw)


def until(check, seconds=20.0):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.1)
    return False


def test_off_unless_turned_on_and_never_on_a_read_only_computer(tmp_path):
    files = share(tmp_path)
    with pytest.raises(FsError) as e:
        Terminals({}, files).open("t1", "share", "")
    assert e.value.code == "terminal_off"
    assert not Terminals({"terminal": {"enabled": True}}, Files({"share": str(tmp_path / "share")}, writable=False)).enabled


def test_only_in_a_shared_folder(tmp_path):
    terms = Terminals({"terminal": {"enabled": True, "shell": SHELL}}, share(tmp_path))
    for path, code in ((".ssh", "forbidden"), ("../..", "forbidden"), ("a.txt", "not_dir"), ("nowhere", "not_dir")):
        with pytest.raises(FsError) as e:
            terms.open(f"t-{code}-{path}", "share", path)
        assert e.value.code == code, path
    assert terms.list() == []


def test_the_shell_gets_the_user_s_environment_not_the_node_s(monkeypatch):
    monkeypatch.setenv("BASE_STATE_DIR", "/tmp/x")
    monkeypatch.setenv("BASE_ADDED", "PYTHONUTF8")
    monkeypatch.setenv("PYTHONUTF8", "1")
    monkeypatch.setenv("HOME_THING", "kept")
    env = shell_env()
    assert "BASE_STATE_DIR" not in env and "BASE_ADDED" not in env and "PYTHONUTF8" not in env
    assert env["HOME_THING"] == "kept" and env["TERM"] == "xterm-256color"


def test_a_shell_opens_in_the_folder_and_does_what_is_typed(tmp_path):
    """A real shell in a pseudo-terminal: a folder made from it appears in the shared folder, what it prints is pushed
    while a page watches and kept for one attaching, and it ends when told to."""
    terms = Terminals({"terminal": {"enabled": True, "shell": SHELL}}, share(tmp_path))
    pushed = []
    terms.sink = pushed.append
    r = terms.open("t1", "share", "sub", cols=90, rows=30, watch=True)
    assert r["id"] == "t1" and r["cwd"] == str((tmp_path / "share" / "sub").resolve()) and r["ended"] is None
    terms.input("t1", "mkdir made-here\r")
    assert until(lambda: (tmp_path / "share" / "sub" / "made-here").is_dir())
    terms.input("t1", "echo base-was-here\r")
    printed = lambda: "".join(p.get("out", "") for p in pushed)  # noqa: E731
    assert until(lambda: printed().count("base-was-here") >= 2)  # typed (echoed), then printed
    terms.resize("t1", 60, 20)
    # what a page attaching gets: all of it, or only what it lacks; the offsets are those of the pushes
    whole = terms.attach("t1")
    assert whole["reset"] and whole["text"] == printed()[:len(whole["text"])]
    tail = terms.attach("t1", since=whole["to"] - 5)
    assert not tail["reset"] and len(tail["text"]) >= 5
    terms.detach("t1")
    terms.detach("t1")
    assert terms.list()[0]["watched"]  # the first page still there
    terms.close("t1")
    assert until(lambda: any("end" in p for p in pushed))
    assert terms.list()[0]["ended"] is not None
    with pytest.raises(FsError):
        terms.close("nope")


class FakePty:
    """A pty whose program prints back what is typed: the buffer and the pushes, without a shell."""

    def __init__(self, argv, cwd, env, cols, rows):
        self.size = (cols, rows)
        self.out = []
        self.cv = threading.Condition()
        self.dead = False

    def read(self):
        with self.cv:
            self.cv.wait_for(lambda: self.out or self.dead)
            return self.out.pop(0) if self.out else b""

    def write(self, data):
        with self.cv:
            self.out.append(data)
            self.cv.notify_all()

    def resize(self, cols, rows):
        self.size = (cols, rows)

    def kill(self):
        with self.cv:
            self.dead = True
            self.cv.notify_all()

    def wait(self):
        return 0

    def done(self):
        pass


def test_what_a_page_gets_and_when_it_is_pushed(tmp_path, monkeypatch):
    monkeypatch.setattr(terminal, "Pty", FakePty)
    monkeypatch.setattr(terminal, "BUFFER", 50)
    terms = Terminals({"terminal": {"enabled": True, "shell": "fake"}}, share(tmp_path))
    pushed = []
    terms.sink = pushed.append
    terms.open("t", "share", "")  # no page yet: kept, not pushed
    terms.input("t", "first line\n")
    assert until(lambda: terms.get("t").since(0)["to"] == 11)
    assert pushed == []
    a = terms.attach("t")
    assert (a["text"], a["to"], a["reset"], a["watched"]) == ("first line\n", 11, True, True)
    terms.input("t", "é second\n")  # not ASCII: offsets count characters
    assert until(lambda: pushed)
    assert pushed[0] == {"id": "t", "at": 11, "out": "é second\n"}
    # past BUFFER: the oldest dropped; a page further back starts over, from a line's start
    for i in range(10):
        terms.input("t", f"line {i} of many\n")  # 15 characters each
    assert until(lambda: terms.get("t").since(0)["to"] == 170)
    lines = "".join(f"line {i} of many\n" for i in range(6, 10))
    assert terms.get("t").since(0) == {"text": lines, "to": 170, "reset": True}
    assert terms.get("t").since(165) == {"text": "many\n", "to": 170, "reset": False}
    # dropped in the middle of a line: from the next line's start
    terms.input("t", "a line cut")
    terms.input("t", " in two\n" + "x" * 44 + "\n")
    assert until(lambda: terms.get("t").since(0)["to"] == 170 + 10 + 8 + 45)
    assert terms.get("t").since(0)["text"] == "x" * 44 + "\n"
    terms.unwatch_all()  # the hub gone: nothing pushed until a page attaches again
    n = len(pushed)
    terms.input("t", "unseen\n")
    assert until(lambda: terms.get("t").since(0)["to"] == 240)
    assert len(pushed) == n
    # a day unwatched and quiet: ended; ended a while: forgotten
    monkeypatch.setattr(terminal, "IDLE", 0)
    terms.get("t").last = time.time() - 1
    terms.sweep()
    assert until(lambda: terms.get("t").code is not None)
    monkeypatch.setattr(terminal, "KEEP_ENDED", 0)
    terms.get("t").ended = time.time() - 1
    terms.sweep()
    assert terms.list() == []


class FakeNode:
    """The node's end of the connection: what the hub asks and tells it."""

    def __init__(self):
        self.calls, self.notes = [], []

    async def call(self, method, params, timeout):
        self.calls.append((method, params))
        if method == "term.open":
            return {"id": params["id"], "cwd": "/home/alex/notes", "shell": "zsh", "started": 1.0, "root": "home",
                    "path": "notes", "text": "hello", "to": 5, "reset": False, "ended": None, "code": None}
        if method == "term.attach":
            return {"id": params["id"], "cwd": "/home/alex/notes", "shell": "zsh", "started": 1.0, "root": "home",
                    "path": "notes", "text": "lo", "to": 5, "reset": False, "ended": None, "code": None}
        raise AssertionError(method)

    async def notify(self, method, params):
        self.notes.append((method, params))


async def test_the_hub_between_the_page_and_the_shell(tmp_path, monkeypatch):
    monkeypatch.setenv("BASE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("BASE_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "config").mkdir()
    app = create_app(dev=True)
    nodes = app["nodes"]
    node = FakeNode()
    nodes.conns["home"] = node
    nodes.snapshots["home"] = {"features": ["terminal"], "terminal": True}
    origin = {"Origin": "http://127.0.0.1:8770"}
    c = TestClient(TestServer(app))
    await c.start_server()
    try:
        # from another site, or a node without terminals: refused before any shell opens
        r = await c.get("/api/terminals/home?root=home&path=notes", headers={"Origin": "https://evil.example"})
        assert r.status == 403
        nodes.snapshots["work"] = {"features": []}
        r = await c.get("/api/terminals/work?root=home", headers=origin)
        assert r.status == 409
        assert node.calls == []
        ws = await c.ws_connect("/api/terminals/home?root=home&path=notes&cols=100&rows=30", headers=origin)
        hello = await ws.receive_json(timeout=5)
        tid = hello["id"]
        assert hello["t"] == "hello" and hello["cwd"] == "/home/alex/notes"
        assert node.calls[0] == ("term.open", {"id": tid, "root": "home", "path": "notes", "cols": "100", "rows": "30",
                                               "watch": True})
        assert await ws.receive_json(timeout=5) == {"t": "out", "text": "hello", "to": 5, "reset": False}
        # pushed by the node: what the page has already is dropped, the rest goes on, in order
        nodes._push("home", "term", {"id": tid, "at": 0, "out": "hello"})
        nodes._push("home", "term", {"id": tid, "at": 3, "out": "lo world"})
        nodes._push("home", "term", {"id": tid, "at": 11, "out": "!"})
        nodes._push("home", "term", {"id": "another", "at": 0, "out": "not this page's"})
        assert await ws.receive_json(timeout=5) == {"t": "out", "text": " world", "to": 11}
        assert await ws.receive_json(timeout=5) == {"t": "out", "text": "!", "to": 12}
        # typed, then a new size: told to the node in that order
        await ws.send_json({"in": "ls\r"})
        await ws.send_json({"size": [80, 24]})
        await ws.send_json({"in": "x" * 100_000})  # a paste: cut at what a page may send at once
        for _ in range(50):
            if len(node.notes) >= 3:
                break
            await asyncio.sleep(0.05)
        assert node.notes[0] == ("term.input", {"id": tid, "data": "ls\r"})
        assert node.notes[1] == ("term.resize", {"id": tid, "cols": 80, "rows": 24})
        assert len(node.notes[2][1]["data"]) == 64 * 1024
        nodes._push("home", "term", {"id": tid, "end": 0})
        assert await ws.receive_json(timeout=5) == {"t": "end", "code": 0}
        await ws.close()
        for _ in range(50):
            if node.notes[-1][0] == "term.detach":
                break
            await asyncio.sleep(0.05)
        assert node.notes[-1] == ("term.detach", {"id": tid})
        assert (await (await c.get("/api/events")).json())["events"][0]["kind"] == "terminal"
        # back to it from another page: from where that page is; the node gone meanwhile: the page attaches again
        ws = await c.ws_connect(f"/api/terminals/home?id={tid}&since=3", headers=origin)
        assert (await ws.receive_json(timeout=5))["t"] == "hello"
        assert node.calls[-1] == ("term.attach", {"id": tid, "since": 3})
        assert await ws.receive_json(timeout=5) == {"t": "out", "text": "lo", "to": 5, "reset": False}
        for w in nodes.watching[("home", tid)]:
            w.put({"offline": True})
        msg = await ws.receive(timeout=5)
        assert msg.type.name in ("CLOSE", "CLOSED", "CLOSING") or ws.closed
        await ws.close()
        # the page's CSP lets it reach the terminal's socket
        page = await c.get("/")
        assert "ws://127.0.0.1:8770" in page.headers["Content-Security-Policy"]
    finally:
        nodes.conns.pop("home", None)
        await c.close()


@pytest.mark.skipif(sys.platform == "win32", reason="the login shell from the passwd database: not on Windows")
def test_the_default_shell_is_the_login_shell():
    import pwd

    assert terminal.default_shell() == [pwd.getpwuid(os.getuid()).pw_shell or "/bin/sh", "-l"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_the_default_shell_on_windows_is_powershell_when_there_is_one():
    import shutil

    found = shutil.which("pwsh") or shutil.which("powershell")
    assert terminal.default_shell()[0] == (found or os.environ.get("COMSPEC") or "cmd.exe")
