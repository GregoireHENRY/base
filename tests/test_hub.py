import argparse
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from base.hub import auth
from base.hub.server import create_app


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("BASE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("BASE_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "projects.toml").write_text(
        '[[project]]\nid = "sim"\nname = "sim"\npaths = { work = "~/projects/sim" }\nagents = ["work-sim"]\n')
    return tmp_path


async def client(app):
    c = TestClient(TestServer(app))
    await c.start_server()
    return c


def allow_waiting(app) -> None:
    """The user's OK, given from a device already in, to every device waiting for it."""
    app["db"].run("UPDATE devices SET approved = ? WHERE approved IS NULL AND revoked IS NULL", time.time())


async def test_login_flow(env):
    app = create_app()
    key = auth.new_key()
    app["db"].set("key", auth.digest(key))
    c = await client(app)
    try:
        assert (await c.get("/api/overview")).status == 401
        page = await c.get("/")
        assert "login" in (await page.text()).lower()
        assert (await c.post("/api/login", json={"key": "nope"}, headers={"X-Base": "1"})).status == 401
        r = await c.post("/api/login", json={"key": key, "device": "test"}, headers={"X-Base": "1"})
        assert r.status == 202  # a new device waits for the user's OK: test_a_new_device_waits_for_the_user_s_ok
        allow_waiting(app)
        r = await c.get("/api/overview")
        assert r.status == 200 and (await r.json())["me"]["name"] == "test"
        # changes need the X-Base header (no cross-site forms)
        assert (await c.post("/api/tasks", json={"project": "sim", "title": "x"})).status == 403
        r = await c.post("/api/tasks", json={"project": "sim", "title": "Run case"}, headers={"X-Base": "1"})
        tid = (await r.json())["id"]
        r = await c.patch(f"/api/tasks/{tid}", json={"status": "review"}, headers={"X-Base": "1"})
        assert (await r.json())["status"] == "review"
        inbox = (await (await c.get("/api/overview")).json())["inbox"]
        assert [i["kind"] for i in inbox] == ["task_review"]
    finally:
        await c.close()


async def test_the_page_at_slash_follows_the_login(env):
    """/ is the login form, then the app, then the form again after logging out. A browser keeps its copy of / and
    asks "changed since <its date>?"; through Cloudflare (which drops the ETag) that date is all it has, and the two
    pages' files are a few ms apart: the answer must be the other page, never a 304 back to the old one."""
    app = create_app()
    key = auth.new_key()
    app["db"].set("key", auth.digest(key))
    c = await client(app)
    later = {"If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT"}  # newer than either file
    try:
        form = await c.get("/")
        assert 'id="login"' in await form.text()
        await c.post("/api/login", json={"key": key, "device": "test"}, headers={"X-Base": "1"})
        waiting = await c.get("/", headers=later)
        assert 'id="login"' in await waiting.text()  # until allowed
        allow_waiting(app)
        page = await c.get("/", headers=later)
        assert page.status == 200 and 'id="tabs"' in await page.text()
        await c.post("/api/logout", headers={"X-Base": "1"})
        again = await c.get("/", headers=later)
        assert again.status == 200 and 'id="login"' in await again.text()
        for r in (form, page, again):  # nothing to revalidate against, nothing kept
            assert r.headers["Cache-Control"] == "no-store"
            assert "Last-Modified" not in r.headers and "ETag" not in r.headers
    finally:
        await c.close()


async def test_unknown_host(env):
    app = create_app(dev=True)
    c = await client(app)
    try:
        assert (await c.get("/api/health", headers={"Host": "evil.example:8770"})).status == 421
    finally:
        await c.close()


async def test_rate_limit(env):
    app = create_app()
    app["db"].set("key", auth.digest(auth.new_key()))
    c = await client(app)
    try:
        for _ in range(5):
            assert (await c.post("/api/login", json={"key": "bad"}, headers={"X-Base": "1"})).status == 401
        assert (await c.post("/api/login", json={"key": "bad"}, headers={"X-Base": "1"})).status == 429
    finally:
        await c.close()


async def test_reports_from_a_windows_node(env):
    (env / "config" / "projects.toml").write_text(
        '[[project]]\nid = "sim"\nname = "sim"\npaths = { home = "C:/projects/sim" }\n')
    app = create_app()
    token = auth.new_token()
    app["db"].run("INSERT INTO nodes (name, token, created) VALUES ('home', ?, 0)", auth.digest(token))
    app["nodes"].snapshots["home"] = {"home": "C:\\Users\\alex", "roots": [{"name": "projects", "path": "C:\\projects"}]}
    c = await client(app)
    h = {"Authorization": f"Bearer {token}"}
    try:
        r = await c.post("/api/agent/result", headers=h,
                         json={"cwd": "c:\\projects\\Sim", "title": "Map", "path": "out\\map.png"})
        d = await r.json()
        assert d["project"] == "sim" and d["shown"]
        data = app["db"].events("sim")[0]["data"]
        assert (data["root"], data["rel"]) == ("projects", "Sim/out/map.png")
    finally:
        await c.close()


async def test_agent_reports(env):
    app = create_app()
    token = auth.new_token()
    app["db"].run("INSERT INTO nodes (name, token, created) VALUES ('work', ?, 0)", auth.digest(token))
    c = await client(app)
    h = {"Authorization": f"Bearer {token}"}
    try:
        assert (await c.post("/api/agent/status", json={"summary": "x"})).status == 401
        r = await c.post("/api/agent/status", headers=h,
                         json={"agent": "work-sim", "cwd": "/x", "summary": "Meshes ready", "blocked": "need data"})
        assert (await r.json())["project"] == "sim"
        r = await c.post("/api/agent/ask", headers=h, json={"agent": "work-sim", "question": "8k or 2k?", "options": ["8k", "2k"]})
        tid = (await r.json())["task"]
        t = app["db"].task(tid)
        assert t["status"] == "input" and t["project"] == "sim" and "- 8k" in t["body"]
        r = await c.post("/api/agent/tasks", headers=h, json={"agent": "work-sim"})
        assert [x["id"] for x in (await r.json())["tasks"]] == [tid]
    finally:
        await c.close()


async def test_scripts_at_this_versions_address(env):
    """Cloudflare keeps .js and .css four hours in the browser: the pages name them at an address per version."""
    import re

    c = await client(create_app(dev=True))
    try:
        html = await (await c.get("/")).text()
        m = re.search(r'"/static/v([0-9a-f]{12})/js/app\.js"', html)
        assert m and "/static/css/app.css" not in html
        r = await c.get(f"/static/v{m.group(1)}/js/agents.js")  # a module app.js imports, relative to it
        assert r.status == 200 and "immutable" in r.headers["Cache-Control"]
        assert (await c.get("/static/js/app.js")).headers["Cache-Control"] == "no-cache"
        assert (await c.get(f"/static/v{m.group(1)}/..%2F..%2Fhub%2Fserver.py")).status == 404
        assert (await (await c.get("/api/overview")).json())["web"] == m.group(1)
    finally:
        await c.close()


async def test_a_big_file_streams_from_its_node_by_parts_and_ranges(env, tmp_path):
    """The node reads a part at a time, through its checks; the hub streams them and answers ranges (seeking)."""
    import base64

    from base.hub import server
    from base.node.files import Files

    (tmp_path / "share").mkdir()
    blob = bytes(range(256)) * 400  # 102,400 bytes
    (tmp_path / "share" / "mesh.obj").write_bytes(blob)
    files = Files({"share": str(tmp_path / "share")})
    asked = []

    async def call(node, method, timeout=30, **params):
        assert method == "fs.raw"
        asked.append((params.get("offset"), params.get("length")))
        return files.raw(params["root"], params["path"], params.get("offset"), params.get("length"))

    app = create_app(dev=True)
    app["nodes"].call = call
    app["nodes"].snapshots["home"] = {"features": ["fs.raw.range"]}
    old = server.RAW_PART
    server.RAW_PART = 30_000
    c = await client(app)
    try:
        r = await c.get("/api/files/home/raw?root=share&path=mesh.obj")
        assert r.status == 200 and await r.read() == blob and r.headers["Accept-Ranges"] == "bytes"
        assert asked == [(0, 0), (0, 30_000), (30_000, 30_000), (60_000, 30_000), (90_000, 12_400)]
        r = await c.get("/api/files/home/raw?root=share&path=mesh.obj", headers={"Range": "bytes=1000-1999"})
        assert r.status == 206 and await r.read() == blob[1000:2000]
        assert r.headers["Content-Range"] == f"bytes 1000-1999/{len(blob)}"
        r = await c.get("/api/files/home/raw?root=share&path=mesh.obj", headers={"Range": "bytes=-10"})
        assert r.status == 206 and await r.read() == blob[-10:]
        r = await c.get("/api/files/home/raw?root=share&path=mesh.obj", headers={"Range": "bytes=999999-"})
        assert r.status == 416
        # a node without parts: the whole file in one answer, as before
        app["nodes"].snapshots["home"] = {}
        asked.clear()
        r = await c.get("/api/files/home/raw?root=share&path=mesh.obj")
        assert await r.read() == blob and asked == [(None, None)]
    finally:
        server.RAW_PART = old
        await c.close()


async def test_a_presentation_shows_as_pdf_pages_made_once(env, tmp_path, monkeypatch):
    """A .pptx in Files said "too large" before: shown now, as PDF pages. The hub fetches it from
    its node by parts, has it made into a PDF once (LibreOffice or PowerPoint, faked here), and serves that PDF,
    again for as long as the file stays as it was; a failure or a missing converter is said, not a blank page."""
    from base.hub import preview, server
    from base.node.files import Files

    (tmp_path / "share").mkdir()
    deck = tmp_path / "share" / "progress.pptx"
    deck.write_bytes(b"PK\x03\x04" + bytes(range(256)) * 300)
    files = Files({"share": str(tmp_path / "share")})
    made, fail, repair = [], [], []

    async def call(node, method, timeout=30, **params):
        if method == "fs.read":
            return files.read(params["root"], params["path"])
        return files.raw(params["root"], params["path"], params.get("offset"), params.get("length"))

    async def convert(src, out):
        made.append(src.read_bytes())
        if fail:
            raise RuntimeError(fail[0])
        out.write_bytes(b"%PDF-1.4 pages of " + src.name.encode())
        return bool(repair)  # PowerPoint had to repair it first

    monkeypatch.setattr(preview, "convert", convert)
    monkeypatch.setattr(preview, "converter", lambda: "PowerPoint")
    monkeypatch.setattr(server, "RAW_PART", 20_000)
    app = create_app(dev=True)
    app["nodes"].call = call
    app["nodes"].snapshots["home"] = {"features": ["fs.raw.range"]}
    c = await client(app)
    url = "/api/files/home/preview?root=share&path=progress.pptx"
    try:
        r = await c.get(url + "&prepare=1")
        assert r.status == 200 and (await r.json()) == {"ready": True, "by": "PowerPoint", "repaired": False}
        assert made == [deck.read_bytes()]  # whole, from parts of 20,000 bytes
        r = await c.get(url)
        assert r.status == 200 and r.headers["Content-Type"] == "application/pdf"
        assert (await r.read()).startswith(b"%PDF-1.4 pages of ") and len(made) == 1  # kept: not made again
        assert not [p for p in preview.folder().iterdir() if p.suffix == ".pptx"]  # the copy fetched is gone
        deck.write_bytes(b"PK\x03\x04 changed")
        await c.get(url + "&prepare=1")
        assert len(made) == 2  # the file changed: made again
        deck.write_bytes(b"PK\x03\x04 one PowerPoint repairs")
        repair.append(True)
        assert (await (await c.get(url + "&prepare=1")).json())["repaired"] is True
        assert (await (await c.get(url + "&prepare=1")).json())["repaired"] is True and len(made) == 3  # kept, said
        deck.write_bytes(b"PK\x03\x04 changed again")
        fail.append("PowerPoint could not make it into pages: it is damaged")
        r = await c.get(url + "&prepare=1")
        assert r.status == 422 and "damaged" in (await r.json())["error"]["message"]
        monkeypatch.setattr(preview, "converter", lambda: None)
        r = await c.get(url + "&prepare=1")
        assert r.status == 501 and "neither LibreOffice nor PowerPoint" in (await r.json())["error"]["message"]
        assert (await c.get("/api/files/home/preview?root=share&path=notes.txt")).status == 400
    finally:
        await c.close()


def test_a_part_goes_through_the_same_checks(tmp_path):
    from base.node.files import CHUNK_MAX, Files, FsError

    (tmp_path / "share").mkdir()
    (tmp_path / "share" / ".env").write_text("TOKEN=x")
    (tmp_path / "share" / "a.bin").write_bytes(b"0123456789")
    files = Files({"share": str(tmp_path / "share")})
    assert files.raw("share", "a.bin", 3, 4)["data"] == "MzQ1Ng=="  # "3456"
    with pytest.raises(FsError):
        files.raw("share", ".env", 0, 4)  # a credential, whatever the offset
    with pytest.raises(FsError):
        files.raw("share", "a.bin", 0, CHUNK_MAX + 1)
    with pytest.raises(FsError):
        files.raw("share", "a.bin", -1, 4)


async def test_the_phone_switch_hides_its_files_and_tells_its_node(env):
    """The phone's switch in base: off, the hub refuses its files and git and lists no folder for it; the
    choice is kept while the phone is away, and told to its node when it changes and at each connection."""
    from base.hub.nodes import NodeError

    app = create_app(dev=True)
    nodes = app["nodes"]
    app["db"].run("INSERT INTO nodes (name, token, created) VALUES ('phone', 'x', 0)")
    nodes.snapshots["phone"] = {"roots": [{"name": "phone", "path": "/storage/emulated/0"}], "android": True,
                                "features": ["share"]}
    nodes.git["phone"] = (0, [{"root": "phone", "path": "notes"}])
    told = []

    class Phone:  # its connection: only the switch is asked here
        async def call(self, method, params, timeout):
            told.append((method, params))
            return {"sharing": params["on"]}

    nodes.conns["phone"] = Phone()
    phone = lambda: {n["name"]: n for n in nodes.state()}["phone"]  # noqa: E731
    c = await client(app)
    try:
        assert phone()["sharing"] and phone()["android"] and phone()["switch"] and phone()["roots"]
        r = await c.post("/api/nodes/phone/share", json={"on": False}, headers={"X-Base": "1"})
        assert r.status == 200 and told == [("node.share", {"on": False})]
        assert phone()["sharing"] is False and phone()["roots"] == []
        with pytest.raises(NodeError) as e:
            await nodes.call("phone", "fs.list", root="phone", path="")
        assert (e.value.code, e.value.status) == ("not_sharing", 403)
        assert (await c.get("/api/files/phone/list?root=phone")).status == 403
        assert "phone" not in (await (await c.get("/api/git")).json())["nodes"]
        await c.post("/api/nodes/phone/share", json={"on": True}, headers={"X-Base": "1"})
        assert told[-1] == ("node.share", {"on": True}) and phone()["sharing"]
        assert "phone" in (await (await c.get("/api/git")).json())["nodes"]
        assert (await c.post("/api/nodes/nobody/share", json={"on": False}, headers={"X-Base": "1"})).status == 404
    finally:
        nodes.conns.pop("phone", None)  # no socket to close
        await c.close()


async def test_a_session_ended_and_past_ones_put_out_of_sight(env):
    """End closes the session's herdr pane through its node; a past session is put out of sight (and back) for
    every device, its transcript left alone."""
    app = create_app(dev=True)
    nodes = app["nodes"]
    app["db"].run("INSERT INTO nodes (name, token, created) VALUES ('home', 'x', 0)")
    sid, old = "11111111-2222-3333-4444-555555555555", "66666666-7777-8888-9999-000000000000"
    nodes.snapshots["home"] = {"features": ["sessions.close"], "sessions": [
        {"id": sid, "name": "home-x", "pane": "w1:p2", "status": "idle", "cwd": "C:/x"}]}
    asked = []

    class Home:  # its connection, answering what is asked here
        async def call(self, method, params, timeout):
            asked.append((method, params))
            return [{"id": old, "title": "old"}, {"id": sid, "title": "home-x"}] if method == "sessions.history" else {}

    nodes.conns["home"] = Home()
    past = lambda r: {s["id"]: s["hidden"] for s in r["sessions"]}  # noqa: E731
    c = await client(app)
    try:
        assert "sessions.close" in {n["name"]: n for n in nodes.state()}["home"]["features"]
        r = await c.post(f"/api/agents/home/{sid}/end", headers={"X-Base": "1"})
        assert r.status == 200 and asked[-1] == ("sessions.close", {"pane": "w1:p2"})
        await c.post(f"/api/agents/home/{old}/hide", json={"hidden": True}, headers={"X-Base": "1"})
        assert past(await (await c.get("/api/agents/home/history")).json()) == {old: True, sid: False}
        await c.post(f"/api/agents/home/{old}/hide", json={"hidden": False}, headers={"X-Base": "1"})
        assert past(await (await c.get("/api/agents/home/history")).json()) == {old: False, sid: False}
    finally:
        nodes.conns.pop("home", None)
        await c.close()


async def test_a_project_renamed_and_a_session_given_to_it_from_the_site(env):
    app = create_app(dev=True)
    c = await client(app)
    x = {"X-Base": "1"}
    try:
        assert (await c.patch("/api/projects/sim", json={"name": "sim v2"}, headers=x)).status == 200
        assert (await c.post("/api/projects/assign", json={"agent": "home-sim", "project": "sim"}, headers=x)).status == 200
        ps = {p["id"]: p for p in (await (await c.get("/api/overview")).json())["projects"]}
        assert ps["sim"]["name"] == "sim v2"
        assert "home-sim" in (env / "config" / "projects.toml").read_text(encoding="utf-8")
        r = await c.patch("/api/projects/nope", json={"name": "x"}, headers=x)
        assert r.status == 400 and "not in projects.toml" in (await r.json())["error"]["message"]
    finally:
        await c.close()


async def test_no_answer_of_the_api_goes_into_a_shared_cache(env, tmp_path):
    """Cloudflare's cache key ignores the login cookie: every /api answer says no-store, or private (files)."""
    from base.node.files import Files

    (tmp_path / "share").mkdir()
    (tmp_path / "share" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    files = Files({"share": str(tmp_path / "share")})

    async def call(node, method, timeout=30, **params):
        return files.raw(params["root"], params["path"], params.get("offset"), params.get("length"))

    app = create_app(dev=True)
    app["nodes"].call = call
    app["nodes"].snapshots["home"] = {"features": ["fs.raw.range"]}
    c = await client(app)
    try:
        for url in ("/api/overview", "/api/health", "/api/devices"):
            assert (await c.get(url)).headers["Cache-Control"] == "no-store", url
        r = await c.get("/api/files/home/raw?root=share&path=a.png")
        assert r.status == 200 and r.headers["Cache-Control"].startswith("private")
    finally:
        await c.close()


async def test_a_file_goes_with_a_message_in_pieces_to_its_computer(env):
    """A PDF in a reply, not only images. Each piece goes to the node's sessions.attach as the page sends
    it; a computer on an older base, without it, is told apart before anything is sent."""
    import base64

    from base.node.client import Node

    node = Node({"node": {"name": "home", "hub": "ws://127.0.0.1:1/node"}, "roots": {"t": str(env)}})
    asked = []

    async def call(name, method, timeout=30, **params):
        asked.append(name)
        return getattr(node, method.split(".")[1])(**params)

    app = create_app(dev=True)
    app["nodes"].call = call
    app["nodes"].snapshots["home"] = {"features": ["sessions.image", "sessions.attach"]}
    app["nodes"].snapshots["work"] = {"features": ["sessions.image"]}
    c = await client(app)
    try:
        h = {"X-Base": "1"}
        pdf = b"%PDF-1.4\n" + b"x" * 100
        piece = lambda raw, **k: {"name": "my notes.pdf", "data": base64.b64encode(raw).decode(), **k}  # noqa: E731
        r = await c.post("/api/agents/home/attach", json=piece(pdf[:40], offset=0, last=False), headers=h)
        assert r.status == 200, await r.text()
        part = (await r.json())["part"]
        r = await c.post("/api/agents/home/attach", json=piece(pdf[40:], offset=40, last=True, part=part), headers=h)
        path = (await r.json())["path"]
        assert path.endswith("my_notes.pdf") and open(path, "rb").read() == pdf
        assert [e["body"] for e in app["db"].events(kinds=("file",))] == [path]
        r = await c.post("/api/agents/work/attach", json=piece(pdf), headers=h)
        assert r.status == 409 and (await r.json())["error"]["code"] == "unknown"
        r = await c.post("/api/agents/home/attach", json=piece(pdf, offset="0"), headers=h)
        assert r.status == 400
        assert asked == ["home", "home"]  # neither the older computer nor a bad piece reached a node
    finally:
        await c.close()


async def test_a_sessions_mode_model_and_effort_from_base(env):
    """Through the routes as the page calls them, to the node's methods with their own parameter names."""
    from base.node import sessions as node_sessions

    calls = []

    async def call(name, method, timeout=30, **params):  # Nodes.call's own signature: name is the node's
        calls.append((name, method, params))
        if method == "sessions.command":  # what the node would run, minus herdr
            assert params["what"] in ("model", "effort")
            return {"ok": True}
        return {"mode": params.get("target") or "auto", "reached": True}

    app = create_app(dev=True)
    app["nodes"].call = call
    app["nodes"].online = lambda name: True
    app["nodes"].snapshots["home"] = {"sessions": [{"id": "s1", "name": "home-main", "pane": "wC:p1", "status": "idle",
                                                     "cwd": "C:/projects/main"}]}
    c = await client(app)
    try:
        h = {"X-Base": "1"}
        r = await c.post("/api/agents/home/s1/command", json={"name": "effort", "value": "medium"}, headers=h)
        assert r.status == 200, await r.text()
        assert calls[-1] == ("home", "sessions.command", {"pane": "wC:p1", "what": "effort", "value": "medium"})
        r = await c.post("/api/agents/home/s1/mode", json={"mode": "manual"}, headers=h)
        assert r.status == 200 and (await r.json())["mode"] == "manual"
        assert (await c.get("/api/agents/home/s1/mode")).status == 200
    finally:
        await c.close()
    # and the node's own check: only its aliases and levels
    with pytest.raises(Exception):
        node_sessions.command("wC:p1", "effort", "medium; rm -rf ~")


async def test_a_browser_logging_in_again_is_one_device(env):
    app = create_app()
    key = auth.new_key()
    app["db"].set("key", auth.digest(key))
    c = await client(app)
    try:
        # the same browser (its cookie kept), three times: allowed once, then in at once
        assert (await c.post("/api/login", json={"key": key, "device": "Windows · Firefox"}, headers={"X-Base": "1"})).status == 202
        allow_waiting(app)
        for _ in range(2):
            assert (await c.post("/api/login", json={"key": key, "device": "Windows · Firefox"}, headers={"X-Base": "1"})).status == 200
        devices = (await (await c.get("/api/devices")).json())["devices"]
        assert len([d for d in devices if not d["revoked"]]) == 1 and len(devices) == 3
        assert next(d for d in devices if not d["revoked"])["current"]
    finally:
        await c.close()


async def test_a_new_device_waits_for_the_user_s_ok(env, monkeypatch):
    """No additional device is added unless the user allows it. The key alone
    opens nothing on a new device: it waits, a code on its screen, until a device already in allows it, seeing the
    same code there (the Inbox, Activity); refused, or too late, it is out. With none in, the hub's CLI allows."""
    from base.__main__ import cmd_devices

    app = create_app()
    key = auth.new_key()
    db = app["db"]
    db.set("key", auth.digest(key))
    srv = TestServer(app)
    user, phone, stranger = TestClient(srv), TestClient(srv), TestClient(srv)  # three browsers, one hub
    for c in (user, phone, stranger):
        await c.start_server()
    x = {"X-Base": "1"}
    login = lambda c, name: c.post("/api/login", json={"key": key, "device": name}, headers=x)  # noqa: E731
    try:
        # the user's own device, the first after a new key: allowed from the hub's computer
        assert (await login(user, "Windows · Firefox")).status == 202
        assert (await user.get("/api/overview")).status == 401
        first = db.one("SELECT id FROM devices WHERE name = 'Windows · Firefox'")["id"]
        cmd_devices(argparse.Namespace(revoke=None, allow=first))
        assert (await user.get("/api/overview")).status == 200
        # a new one: waiting, nothing open to it
        r = await login(phone, "Android · Chrome")
        assert r.status == 202
        code = (await r.json())["code"]
        assert len(code) == 4 and not set(code) & set("01IO")
        for url in ("/api/overview", "/api/files/home/roots", "/api/devices"):
            assert (await phone.get(url)).status == 401
        s = await (await phone.get("/api/login/status")).json()
        assert (s["state"], s["code"], s["name"]) == ("waiting", code, "Android · Chrome") and s["left"] > 0
        # the user sees it with its code, first in the inbox, and in Activity
        inbox = (await (await user.get("/api/overview")).json())["inbox"]
        assert inbox[0]["kind"] == "device" and inbox[0]["device"]["code"] == code
        did = inbox[0]["device"]["id"]
        devices = (await (await user.get("/api/devices")).json())["devices"]
        assert next(d for d in devices if d["id"] == did)["waiting"]
        assert (await phone.post(f"/api/devices/{did}/allow", headers=x)).status == 401  # not by itself
        assert (await user.post(f"/api/devices/{did}/allow", headers=x)).status == 200
        assert (await (await phone.get("/api/login/status")).json())["state"] == "in"
        assert (await phone.get("/api/overview")).status == 200
        assert (await user.post(f"/api/devices/{did}/allow", headers=x)).status == 404  # once
        assert (await login(phone, "Android · Chrome")).status == 200  # in already: in again at once
        # another, refused: out
        assert (await login(stranger, "Linux · Firefox")).status == 202
        other = next(i for i in (await (await user.get("/api/overview")).json())["inbox"] if i["kind"] == "device")
        assert (await user.post(f"/api/devices/{other['device']['id']}/revoke", headers=x)).status == 200
        assert (await (await stranger.get("/api/login/status")).json())["state"] == "out"
        assert (await stranger.get("/api/overview")).status == 401
        kinds = {e["kind"] for e in (await (await user.get("/api/events?limit=50")).json())["events"]}
        assert {"device_asks", "device_allowed", "device_refused"} <= kinds
        # five at once at most
        crowd = [TestClient(srv) for _ in range(5)]
        try:
            for i, c in enumerate(crowd):
                assert (await login(c, f"many {i}")).status == 202
            assert (await login(stranger, "one too many")).status == 429
        finally:
            for c in crowd:  # their sessions only: closing a TestClient closes the server they share
                await c.session.close()
        db.run("UPDATE devices SET revoked = ? WHERE name LIKE 'many %'", time.time())
        # too late: out, and no longer to allow
        monkeypatch.setattr(auth, "WAITING", 0)
        assert (await login(stranger, "late")).status == 202
        assert (await (await stranger.get("/api/login/status")).json())["state"] == "out"
        late = db.one("SELECT id FROM devices WHERE name = 'late'")["id"]
        assert (await user.post(f"/api/devices/{late}/allow", headers=x)).status == 404
    finally:
        for c in (user, phone, stranger):
            await c.close()


async def test_the_user_s_words_in_markdown_too(env):
    """The user's prompt and messages sent while it works come as Markdown, as the agent's texts do; commands do not."""
    async def call(name, method, timeout=30, **params):
        return {"turns": [{"i": 0, "at": "", "end": "", "ms": 1, "final": "ok", "steps": 0, "last": None,
                           "prompt": {"kind": "user", "text": "it asks me\nrun `uv run base join`", "images": 0},
                           "items": [{"t": "user", "text": "and **then**"}]},
                          {"i": 1, "at": "", "end": "", "ms": 1, "final": "", "steps": 0, "last": None,
                           "prompt": {"kind": "command", "text": "/model `x`"}, "items": []}],
                "start": 0, "total": 2, "title": "", "name": "", "cwd": "", "last_at": "", "size": 1}

    app = create_app(dev=True)
    app["nodes"].call = call
    c = await client(app)
    try:
        v = await (await c.get("/api/agents/home/s1/transcript")).json()
        assert "<code>uv run base join</code>" in v["turns"][0]["prompt"]["html"]
        assert "it asks me<br" in v["turns"][0]["prompt"]["html"]  # the user's line breaks kept
        assert "<strong>then</strong>" in v["turns"][0]["items"][0]["html"]
        assert "html" not in v["turns"][1]["prompt"]  # a /command stays as typed
    finally:
        await c.close()


async def test_feedback_on_a_result_goes_to_the_session_that_posted_it(env):
    """From the inbox, or above the file in Files, the user's feedback is typed into the session that posted
    the result (not another of the same name), with its title and file; kept with it; delivered, the result leaves
    the inbox. Its session gone, or not starting on it: kept, and said."""
    calls, answer = [], {}

    async def call(name, method, timeout=30, **params):
        calls.append((name, method, params))
        if method == "fs.read":
            return {"kind": "binary", "name": "map.png", "root": params["root"], "path": params["path"]}
        return answer

    app = create_app(dev=True)
    token = auth.new_token()
    app["db"].run("INSERT INTO nodes (name, token, created) VALUES ('work', ?, 0)", auth.digest(token))
    app["nodes"].call = call
    app["nodes"].online = lambda name: True
    sim = "/Users/alex/projects/sim"
    snap = {"home": "/Users/alex",
            "roots": [{"name": "home", "path": "/Users/alex"}, {"name": "projects", "path": "/Users/alex/projects"}],
            "sessions": [{"id": "s1", "name": "work-sim", "pane": "w1:p1", "status": "idle", "cwd": sim},
                         {"id": "s2", "name": "work-sim", "pane": "w1:p2", "status": "idle", "cwd": sim}]}
    app["nodes"].snapshots["work"] = snap
    c = await client(app)
    h = {"X-Base": "1"}
    try:
        r = await c.post("/api/agent/result", headers={"Authorization": f"Bearer {token}"},
                         json={"agent": "work-sim", "session": "s2", "cwd": sim, "title": "Map", "path": "out/map.png"})
        eid = (await r.json())["event"]
        inbox = (await (await c.get("/api/overview")).json())["inbox"]
        assert [(i["kind"], i["id"]) for i in inbox] == [("result", eid)]
        v = await (await c.get(f"/api/results/{eid}")).json()
        assert (v["title"], v["agent"], v["rel"], v["comments"]) == ("Map", "work-sim", "sim/out/map.png", [])

        r = await c.post(f"/api/results/{eid}/comments", json={"body": "Bigger labels, then the 2k case"}, headers=h)
        d = await r.json()
        assert r.status == 200 and d["sent"] == "work/work-sim" and not d["warning"]
        assert calls[-1] == ("work", "sessions.prompt", {"pane": "w1:p2", "text": f'[base] The user\'s feedback on your result '
                             f'"Map" ({sim}/out/map.png): Bigger labels, then the 2k case'})
        assert [x["body"] for x in d["result"]["comments"]] == ["Bigger labels, then the 2k case"]
        assert (await (await c.get("/api/overview")).json())["inbox"] == []  # answered: out of the inbox

        # the file, through another shared folder than the one it was posted in: its result above it
        f = await (await c.get("/api/files/work/read", params={"root": "home", "path": "projects/sim/out/map.png"})).json()
        assert [(x["id"], len(x["comments"])) for x in f["results"]] == [(eid, 1)]
        f = await (await c.get("/api/files/work/read", params={"root": "projects", "path": "sim/out/other.png"})).json()
        assert f["results"] == []

        answer.update(stalled=True, pressed=True, started=False)  # typed, but no turn started
        d = await (await c.post(f"/api/results/{eid}/comments", json={"body": "and?"}, headers=h)).json()
        assert d["sent"] == "work/work-sim" and "has not started" in d["warning"]
        snap["sessions"] = []  # its session ended
        d = await (await c.post(f"/api/results/{eid}/comments", json={"body": "still there?"}, headers=h)).json()
        assert d["sent"] is None and "no live session" in d["warning"]
        assert [x["sent"] for x in d["result"]["comments"]] == ["work/work-sim", "work/work-sim", None]
        assert (await c.post(f"/api/results/{eid}/comments", json={"body": " "}, headers=h)).status == 400
        assert (await c.get("/api/results/999")).status == 404
    finally:
        await c.close()


async def test_the_inbox_keeps_what_it_showed(env):
    """What comes to the inbox is kept, in case it is dismissed too fast: a session's "finished"
    message stays as it was after the session moved on, dismissed or not. A dismissal from before the history
    began comes back as its session and time, its text untold."""
    from base.hub.server import backfill_inbox_log

    app = create_app(dev=True)
    app["nodes"].online = lambda name: True
    snap = {"sessions": [{"id": "s1", "name": "home-sim", "pane": "w1:p1", "status": "done", "cwd": "C:/projects/sim",
                          "last_at": "2026-11-19T16:00:00Z", "said": "The map is ready: out/map.png"}]}
    app["nodes"].snapshots["home"] = snap
    app["db"].mark_seen("done:home:s0:2026-11-18T10:00:00Z")  # dismissed before the history began
    backfill_inbox_log(app)
    c = await client(app)
    h = {"X-Base": "1"}
    try:
        done = next(i for i in (await (await c.get("/api/overview")).json())["inbox"] if i["kind"] == "agent_done")
        assert (await c.post("/api/seen", json={"key": done["key"]}, headers=h)).status == 200  # dismissed at once
        snap["sessions"][0] |= {"status": "working", "last_at": "2026-11-19T16:05:00Z", "said": "Now the 2k case"}
        assert not [i for i in (await (await c.get("/api/overview")).json())["inbox"] if i["kind"] == "agent_done"]
        hist = await (await c.get("/api/inbox/history")).json()
        kept = [i for i in hist["items"] if i["kind"] == "agent_done"]
        assert [(i["name"], i["text"], i["current"], bool(i["dismissed"])) for i in kept] == [
            ("home-sim", "The map is ready: out/map.png", False, True), ("s0", "", False, True)]
        assert kept[1]["untold"] and not hist["more"]
        backfill_inbox_log(app)  # each start: nothing twice
        assert len((await (await c.get("/api/inbox/history")).json())["items"]) == len(hist["items"])
    finally:
        await c.close()


async def test_the_board_keeps_every_task_to_reread(env):
    """The history of the board's tasks, to reread all that was done: every task, done and
    deleted ones too, newest activity first, each with its latest comment; a deleted one opens as it was."""
    app = create_app(dev=True)
    c = await client(app)
    h = {"X-Base": "1"}
    try:
        ids = [(await (await c.post("/api/tasks", json={"project": "sim", "title": title}, headers=h)).json())["id"]
               for title in ("Old one", "Asked", "Gone")]
        await c.patch(f"/api/tasks/{ids[0]}", json={"status": "done"}, headers=h)
        await c.post(f"/api/tasks/{ids[1]}/comments", json={"kind": "comment", "body": "my words"}, headers=h)
        await c.post(f"/api/tasks/{ids[2]}/comments", json={"kind": "comment", "body": "said before"}, headers=h)
        assert (await c.delete(f"/api/tasks/{ids[2]}", headers=h)).status == 200
        hist = await (await c.get("/api/tasks/history")).json()
        got = {t["title"]: t for t in hist["tasks"]}
        assert [t["title"] for t in hist["tasks"]][0] == "Gone" and set(got) == {"Old one", "Asked", "Gone"}
        assert got["Old one"]["status"] == "done" and not got["Old one"].get("deleted")
        assert got["Asked"]["ncomments"] == 1 and got["Asked"]["latest"]["body"] == "my words"
        assert got["Gone"]["deleted"] and got["Gone"]["latest"]["body"] == "said before"
        gone = await (await c.get(f"/api/tasks/{ids[2]}")).json()
        assert gone["deleted"] and gone["title"] == "Gone" and [x["body"] for x in gone["comments"]] == ["said before"]
        assert (await c.get("/api/tasks/9999")).status == 404
        page = await (await c.get("/api/tasks/history", params={"limit": "1"})).json()
        assert len(page["tasks"]) == 1 and page["more"]
        older = await (await c.get("/api/tasks/history", params={"before": str(page["tasks"][0]["last"])})).json()
        assert [t["title"] for t in older["tasks"]] == [t["title"] for t in hist["tasks"][1:]]
        assert (await (await c.get("/api/tasks/history", params={"project": "other"})).json())["tasks"] == []
    finally:
        await c.close()


async def test_a_result_s_thread_keeps_the_user_s_words_and_the_answers(env):
    """Commenting on a revised plot, the user saw neither their words on the first one nor its
    answer. The revised result follows the first (same agent, same computer, posted after their words reached it);
    the answer is the end of the turn their words started, read from the session's transcript once that turn is
    over, and kept."""
    import datetime

    calls, turns = [], []

    async def call(name, method, timeout=30, **params):
        calls.append(method)
        return {"turns": turns} if method == "sessions.transcript" else {}

    app = create_app(dev=True)
    token = auth.new_token()
    app["db"].run("INSERT INTO nodes (name, token, created) VALUES ('work', ?, 0)", auth.digest(token))
    app["nodes"].call = call
    app["nodes"].online = lambda name: True
    sim = "/Users/alex/projects/sim"
    pipe = {"id": "s2", "name": "work-pipeline", "pane": "w6:pT", "status": "idle", "cwd": sim}
    app["nodes"].snapshots["work"] = {"roots": [{"name": "projects", "path": "/Users/alex/projects"}], "sessions": [pipe]}
    c = await client(app)
    h, node = {"X-Base": "1"}, {"Authorization": f"Bearer {token}"}
    post = {"agent": "work-pipeline", "session": "s2", "cwd": sim, "path": "out/vs_ref.png"}

    def later(s):
        return datetime.datetime.fromtimestamp(datetime.datetime.now().timestamp() + s, datetime.timezone.utc).isoformat()

    try:
        first = (await (await c.post("/api/agent/result", headers=node, json=post | {"title": "Ours vs reference"})).json())["event"]
        await c.post("/api/agent/result", headers=node, json=post | {"agent": "work-sim", "session": "s9", "title": "Other"})
        await c.post(f"/api/results/{first}/comments", json={"body": "rename our model to sim model"}, headers=h)
        second = (await (await c.post("/api/agent/result", headers=node,
                                      json=post | {"title": "Ours vs reference (revised)", "note": "renamed"})).json())["event"]
        # the same agent's result on something else is a thread of its own (residuals showed under the model comparison)
        residuals = (await (await c.post("/api/agent/result", headers=node,
                                         json=post | {"title": "Residuals", "path": "out/residuals.png"})).json())["event"]
        assert [i["t"] for i in (await (await c.get(f"/api/results/{residuals}")).json())["thread"]] == ["result"]
        # a remake under another name, its title the same but for a last "(…)", follows it
        v3 = (await (await c.post("/api/agent/result", headers=node,
                                  json=post | {"title": "Ours vs reference (v3)", "path": "out/vs_ref_v3.png"})).json())["event"]
        assert [i.get("title") for i in (await (await c.get(f"/api/results/{v3}")).json())["thread"] if i["t"] == "result"] == [
            "Ours vs reference", "Ours vs reference (v3)"]
        turns.append({"i": 7, "at": "", "end": later(5), "final": "Done: sim model.", "items": [],
                      "prompt": {"kind": "user", "text": "[base] The user's feedback on your result \"Ours vs reference\" "
                                                         "(/x): rename our model to sim model"}})
        v = await (await c.get(f"/api/results/{second}")).json()
        assert [(i["t"], i.get("title") or i.get("body")) for i in v["thread"]] == [
            ("result", "Ours vs reference"), ("comment", "rename our model to sim model"),
            ("result", "Ours vs reference (revised)"), ("answer", "Done: sim model.")]
        assert v["thread"][1]["answered"] and v["thread"][3]["actor"] == "work-pipeline"
        # each knows its moment in the chat: the result's session, the user's words typed into it, its answer read there
        assert (v["thread"][0]["session"], v["thread"][1]["session"], v["thread"][3]["session"]) == ("s2", "work/s2", "work/s2")
        n = calls.count("sessions.transcript")
        await c.get(f"/api/results/{second}")
        assert calls.count("sessions.transcript") == n  # kept: not read again

        # words it is still working on: no answer yet, and nothing kept
        await c.post(f"/api/results/{second}/comments", json={"body": "and the edges too"}, headers=h)
        pipe["status"] = "working"
        turns.append({"i": 8, "at": "", "end": later(10), "final": "Looking at the rim", "items": [],
                      "prompt": {"kind": "user", "text": "[base] The user's feedback on your result "
                                                         "\"Ours vs reference (revised)\" (/x): and the edges too"}})
        v = await (await c.get(f"/api/results/{second}")).json()
        mine = [(i["body"], i["answered"]) for i in v["thread"] if i["t"] == "comment"]
        assert mine == [("rename our model to sim model", True), ("and the edges too", False)]
        assert len([i for i in v["thread"] if i["t"] == "answer"]) == 1
        # the same words sent twice went into one turn: its answer shows once
        await c.post(f"/api/results/{first}/comments", json={"body": "rename our model to sim model"}, headers=h)
        v = await (await c.get(f"/api/results/{second}")).json()
        assert [i["body"] for i in v["thread"] if i["t"] == "answer"].count("Done: sim model.") == 1
        pipe["status"] = "idle"
        v = await (await c.get(f"/api/results/{second}")).json()
        assert [i.get("body") for i in v["thread"] if i["t"] == "answer"] == ["Done: sim model.", "Looking at the rim"]
    finally:
        await c.close()


async def test_a_task_s_comments_know_where_they_were_said(env):
    """A click on a task's comment opens that moment in the agent's chat. An agent's words keep the session that
    reported them; the user's words, the session they were typed into; a comment kept on base only, none."""
    async def call(name, method, timeout=30, **params):
        return {}

    app = create_app(dev=True)
    token = auth.new_token()
    app["db"].run("INSERT INTO nodes (name, token, created) VALUES ('work', ?, 0)", auth.digest(token))
    app["nodes"].call = call
    app["nodes"].online = lambda name: True
    app["nodes"].snapshots["work"] = {"sessions": [{"id": "s2", "name": "work-pipeline", "pane": "w6:pT", "status": "idle",
                                                    "cwd": "/Users/alex/projects/sim"}]}
    c = await client(app)
    h, node = {"X-Base": "1"}, {"Authorization": f"Bearer {token}"}
    me = {"agent": "work-pipeline", "session": "s2", "cwd": "/Users/alex/projects/sim"}
    try:
        tid = (await (await c.post("/api/agent/task_add", headers=node, json=me | {"title": "Switch to the new grid"})).json())["id"]
        await c.post("/api/agent/task_update", headers=node, json=me | {"id": tid, "note": "Meshes remade"})
        await c.post(f"/api/tasks/{tid}/comments", json={"kind": "comment-send", "body": "and the inputs?"}, headers=h)
        await c.post(f"/api/tasks/{tid}/comments", json={"kind": "comment", "body": "for me only"}, headers=h)
        got = [(x["actor"], x["body"], x["session"]) for x in (await (await c.get(f"/api/tasks/{tid}")).json())["comments"]]
        assert got == [("work-pipeline", "Meshes remade", "work/s2"), ("you", "and the inputs?", "work/s2"),
                       ("you", "for me only", None)]
    finally:
        await c.close()


async def test_a_step_left_for_the_user_is_done_not_answered(env):
    """A step only the user can take sat in Needs you with Answer and Comment, as a question would. A task its agent
    puts in input itself is a step for the user (asked false), done from base and typed nowhere unless they add a
    note; a question asked through base is still answered, and once answered and put back in input by its agent, it
    is a step again."""
    told = []

    async def call(name, method, timeout=30, **params):
        if method == "sessions.prompt":
            told.append(params["text"])
        return {}

    app = create_app(dev=True)
    token = auth.new_token()
    app["db"].run("INSERT INTO nodes (name, token, created) VALUES ('work', ?, 0)", auth.digest(token))
    app["nodes"].call = call
    app["nodes"].online = lambda name: True
    app["nodes"].snapshots["work"] = {"sessions": [{"id": "s2", "name": "work-sim", "pane": "w6:pT",
                                                    "status": "idle", "cwd": "/Users/alex/projects/sim"}]}
    c = await client(app)
    h, node = {"X-Base": "1"}, {"Authorization": f"Bearer {token}"}
    me = {"agent": "work-sim", "session": "s2", "cwd": "/Users/alex/projects/sim"}

    async def needs_you():
        return {i["task"]["id"]: i["task"]["asked"] for i in (await (await c.get("/api/overview")).json())["inbox"]
                if i["kind"] == "task_input"}

    try:
        step = (await (await c.post("/api/agent/task_add", headers=node,
                                    json=me | {"title": "Renew your key on the site", "status": "input"})).json())["id"]
        asked = (await (await c.post("/api/agent/ask", headers=node, json=me | {"question": "Which mesh first?"})).json())
        question = asked["task"]
        assert await needs_you() == {step: False, question: True}
        assert (await (await c.get(f"/api/tasks/{step}")).json())["asked"] is False
        # done alone: to Done, and typed into no session
        r = await (await c.post(f"/api/tasks/{step}/comments", json={"kind": "done", "body": ""}, headers=h)).json()
        assert r["task"]["status"] == "done" and r["sent"] is None and told == []
        # the question answered, then put back in input by its agent: a step now
        await c.post(f"/api/tasks/{question}/comments", json={"kind": "answer", "body": "the big one"}, headers=h)
        assert told == [f'[base] The user\'s answer on task #{question} "Which mesh first?": the big one']
        await c.post("/api/agent/task_update", headers=node, json=me | {"id": question, "status": "input"})
        assert await needs_you() == {question: False}
        # done with a note: the note goes to its agent
        r = await (await c.post(f"/api/tasks/{question}/comments", json={"kind": "done", "body": "set them all"},
                                headers=h)).json()
        assert r["task"]["status"] == "done" and r["sent"] == "work/work-sim"
        assert told[-1] == f'[base] The user marked task #{question} "Which mesh first?" done: set them all'
        # an empty answer or comment is still refused
        assert (await c.post(f"/api/tasks/{question}/comments", json={"kind": "answer", "body": " "}, headers=h)).status == 400
    finally:
        await c.close()


async def test_a_task_to_review_shows_what_its_agent_did(env):
    """A task to review sat in the inbox with its plan above Approve: did Approve accept the plan, or the work? A task
    to review shows what its agent said since handing it over (the latest), its plan only when it said nothing
    since; approved, it goes to Done and nothing is typed anywhere."""
    told = []

    async def call(name, method, timeout=30, **params):
        if method == "sessions.prompt":
            told.append(params["text"])
        return {}

    app = create_app(dev=True)
    token = auth.new_token()
    app["db"].run("INSERT INTO nodes (name, token, created) VALUES ('work', ?, 0)", auth.digest(token))
    app["nodes"].call = call
    app["nodes"].online = lambda name: True
    app["nodes"].snapshots["work"] = {"sessions": [{"id": "s2", "name": "work-sim", "pane": "w6:pT",
                                                    "status": "idle", "cwd": "/Users/alex/projects/sim"}]}
    c = await client(app)
    h, node = {"X-Base": "1"}, {"Authorization": f"Bearer {token}"}
    me = {"agent": "work-sim", "session": "s2", "cwd": "/Users/alex/projects/sim"}

    async def to_review():
        return {i["task"]["id"]: i["text"] for i in (await (await c.get("/api/overview")).json())["inbox"]
                if i["kind"] == "task_review"}

    async def update(tid, **d):
        assert (await c.post("/api/agent/task_update", headers=node, json=me | {"id": tid} | d)).status == 200

    try:
        job = (await (await c.post("/api/agent/task_add", headers=node, json=me | {
            "title": "Step 6: smoothing", "body": "Each cell averaged with its neighbours.", "status": "doing"})).json())["id"]
        await update(job, note="CPU side first.")
        # handed over without a word: its plan, not what was said of the work in progress
        await update(job, status="review")
        assert await to_review() == {job: "Each cell averaged with its neighbours."}
        # back in progress, then handed over with its report in the same call, then a word more: the latest since
        await update(job, status="doing")
        await update(job, status="review", note="Done, commit 1a2b3c4.")
        assert await to_review() == {job: "Done, commit 1a2b3c4."}
        await update(job, note="Pushed.")
        assert await to_review() == {job: "Pushed."}
        # approved: to Done, typed into no session
        r = await (await c.post(f"/api/tasks/{job}/comments", json={"kind": "approve", "body": ""}, headers=h)).json()
        assert r["task"]["status"] == "done" and r["sent"] is None and told == []
        assert await to_review() == {}
    finally:
        await c.close()


async def test_linked_tasks_keep_their_agents_informed(env):
    """Related tasks notify each other of how both evolve. Linked
    on the board, each task's agent is told of the other (once when one session holds both); what an agent then does
    on one (a note, a status, a result) is told to the other's agent, never back to its own session, and not twice
    in two minutes; agents see the links in list_tasks and read a linked task with get_task."""
    import asyncio

    typed = []

    async def call(name, method, timeout=30, **params):
        if method == "sessions.prompt":
            typed.append((params["pane"], params["text"]))
        return {}

    app = create_app(dev=True)
    token = auth.new_token()
    app["db"].run("INSERT INTO nodes (name, token, created) VALUES ('work', ?, 0)", auth.digest(token))
    app["nodes"].call = call
    app["nodes"].online = lambda name: True
    cwd = "/Users/alex/projects/sim"
    app["nodes"].snapshots["work"] = {"sessions": [
        {"id": "s1", "name": "work-pipeline", "pane": "w1:p1", "status": "idle", "cwd": cwd},
        {"id": "s2", "name": "work-sim", "pane": "w1:p2", "status": "idle", "cwd": cwd}]}
    c = await client(app)
    h, node = {"X-Base": "1"}, {"Authorization": f"Bearer {token}"}
    pipe = {"agent": "work-pipeline", "session": "s1", "cwd": cwd}
    sim = {"agent": "work-sim", "session": "s2", "cwd": cwd}

    async def settled():
        while app["background"]:
            await asyncio.sleep(0.01)

    try:
        add = lambda who, title: c.post("/api/agent/task_add", headers=node, json=who | {"title": title})
        one = (await (await add(pipe, "North region tiles")).json())["id"]
        two = (await (await add(pipe, "Stereo and shading")).json())["id"]
        three = (await (await add(sim, "Shape pipeline")).json())["id"]

        r = await (await c.post(f"/api/tasks/{one}/links", json={"other": two}, headers=h)).json()
        assert r["told"] == ["work/work-pipeline"] and len(typed) == 1  # one session holds both: told once
        assert f"#{one}" in typed[0][1] and f"#{two}" in typed[0][1]
        assert [x["id"] for x in r["task"]["related"]] == [two]

        typed.clear()
        r = await (await c.post(f"/api/tasks/{three}/links", json={"other": two}, headers=h)).json()
        assert sorted(r["told"]) == ["work/work-pipeline", "work/work-sim"]
        assert sorted(p for p, _ in typed) == ["w1:p1", "w1:p2"]
        tasks = {t["id"]: t["related"] for t in (await (await c.get("/api/tasks")).json())["tasks"]}
        assert tasks == {one: [two], two: [one, three], three: [two]}

        # work-sim notes on its task: work-pipeline hears it (task two is linked); work-sim does not hear itself
        typed.clear()
        await c.post("/api/agent/task_update", headers=node, json=sim | {"id": three, "note": "a new stereo matcher", "status": "doing"})
        await settled()
        assert [p for p, _ in typed] == ["w1:p1"]
        assert "a new stereo matcher" in typed[0][1] and f"#{three}" in typed[0][1] and "To do to In progress" in typed[0][1]
        await c.post("/api/agent/task_update", headers=node, json=sim | {"id": three, "note": "and another"})
        await settled()
        assert len(typed) == 1  # not twice in two minutes: it stays on the board

        # work-pipeline's note on task two: work-sim hears it (three); work-pipeline's own session is not told of one
        typed.clear()
        await c.post("/api/agent/task_update", headers=node, json=pipe | {"id": two, "note": "both need the same pole"})
        await settled()
        assert [p for p, _ in typed] == ["w1:p2"]

        listed = (await (await c.post("/api/agent/tasks", headers=node, json=pipe)).json())["tasks"]
        assert {t["id"]: t["related"] for t in listed}[two] == [one, three]
        got = await (await c.post("/api/agent/task_get", headers=node, json=pipe | {"id": three})).json()
        assert got["title"] == "Shape pipeline" and [x["id"] for x in got["related"]] == [two]
        assert [x["text"] for x in got["comments"]] == ["a new stereo matcher", "and another"]

        r = await (await c.delete(f"/api/tasks/{three}/links/{two}", headers=h)).json()
        assert r["task"]["related"] == []
        await c.delete(f"/api/tasks/{one}", headers=h)
        assert {t["id"]: t["related"] for t in (await (await c.get("/api/tasks")).json())["tasks"]}[two] == []
    finally:
        await c.close()


async def test_a_task_links_its_notes_and_results(env):
    """A task's text and comments link the pages and files they name, and its results show with their
    page or their file in Files; a computer that stopped sharing its files gives no Files link."""
    app = create_app(dev=True)
    token = auth.new_token()
    app["db"].run("INSERT INTO nodes (name, token, created) VALUES ('work', ?, 0)", auth.digest(token))
    app["nodes"].snapshots["work"] = {"home": "/Users/alex", "roots": [{"name": "home", "path": "/Users/alex"}]}
    c = await client(app)
    node = {"Authorization": f"Bearer {token}"}
    me = {"agent": "work-sim", "cwd": "/Users/alex/projects/sim"}
    try:
        tid = (await (await c.post("/api/agent/task_add", headers=node, json=me | {
            "title": "Meeting", "body": "Note: `~/projects/sim/notes/README.md`, deck https://claude.ai/artifact/abc"})).json())["id"]
        await c.post("/api/agent/result", headers=node, json=me | {"task": tid, "title": "Slides", "url": "https://claude.ai/artifact/abc"})
        await c.post("/api/agent/result", headers=node, json=me | {"task": tid, "title": "Plot", "path": "out/map.png"})
        t = await (await c.get(f"/api/tasks/{tid}", headers={"X-Base": "1"})).json()
        assert 'href="#files/work/home/projects/sim/notes/README.md"' in t["html"]
        assert '<a href="https://claude.ai/artifact/abc"' in t["html"]
        assert {(r["title"], r["url"], r["root"], r["rel"]) for r in t["results"]} == {
            ("Slides", "https://claude.ai/artifact/abc", None, None), ("Plot", None, "home", "projects/sim/out/map.png")}
        plot = next(x for x in t["comments"] if "Plot" in x["body"])
        assert 'href="#files/work/home/projects/sim/out/map.png"' in plot["html"]
        app["db"].set("share:work", "0")
        t = await (await c.get(f"/api/tasks/{tid}", headers={"X-Base": "1"})).json()
        assert "#files/" not in t["html"] and all(r["root"] is None for r in t["results"])
    finally:
        await c.close()


async def test_a_transcript_links_the_files_its_agent_names(env):
    """In the Agents tab, the files and folders a reply names open in Files, the
    paths it writes from its folder too; in words sent to it, whole paths only; none once its computer stops sharing
    its files, nor any outside the folders it shares."""
    text = ("Detections: [pipeline_detections.csv](/Users/alex/projects/x/out/share/pipeline_detections.csv), the day in `out/day/`,"
            " the plot [map](out/map.png), the code `src/a.py:42`, [up](../../../etc/passwd)")

    async def call(name, method, timeout=30, **params):
        return {"turns": [{"i": 0, "at": "", "end": "", "ms": 1, "final": text, "steps": 0, "last": None,
                           "prompt": {"kind": "peer",
                                      "text": "see [mine](out/map.png) and /Users/alex/projects/x/out/map.png"},
                           "items": [{"t": "text", "text": text}]}],
                "start": 0, "total": 1, "title": "", "name": "", "cwd": "/Users/alex/projects/x", "last_at": "", "size": 1}

    app = create_app(dev=True)
    app["nodes"].call = call
    app["nodes"].snapshots["work"] = {"home": "/Users/alex", "roots": [{"name": "home", "path": "/Users/alex"}]}
    c = await client(app)
    at = "#files/work/home/projects/x/"
    try:
        turn = (await (await c.get("/api/agents/work/s1/transcript")).json())["turns"][0]
        for html in (turn["final_html"], turn["items"][0]["html"]):
            assert f'<a href="{at}out/share/pipeline_detections.csv">pipeline_detections.csv</a>' in html
            assert f'<a href="{at}out/day"><code>out/day/</code></a>' in html
            assert f'<a href="{at}out/map.png">map</a>' in html
            assert f'<a href="{at}src/a.py"><code>src/a.py:42</code></a>' in html
            assert html.count("<a ") == 4 and ", up</p>" in html
        said = turn["prompt"]["html"]
        assert "see mine and " in said and said.count("<a ") == 1 and f'href="{at}out/map.png"' in said
        app["db"].set("share:work", "0")
        turn = (await (await c.get("/api/agents/work/s1/transcript")).json())["turns"][0]
        assert "<a " not in turn["final_html"] and "pipeline_detections.csv, the day" in turn["final_html"]
    finally:
        await c.close()
