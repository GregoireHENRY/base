"""The hub: base's server. It serves the site, answers the browser from its database and from the nodes,
and takes the agents' reports. It listens on 127.0.0.1 only; cloudflared brings the outside to it."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import ntpath
import os
import posixpath
import re
import secrets
import time
import warnings
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from aiohttp import web

from .. import __version__
from ..config import config_dir, load, state_dir
from . import auth, preview
from . import projects as proj
from .db import DB, LABELS, STATUSES
from .nodes import NodeError, Nodes
from .render import MARKDOWN, markdown

log = logging.getLogger("base.hub")
warnings.filterwarnings("ignore", category=web.NotAppKeyWarning)  # plain string keys, on purpose: one small app
# types aiohttp's own table lacks (it keeps one of its own: mimetypes.add_type changed nothing)
TYPES = {".apk": "application/vnd.android.package-archive"}  # the Android app, at /static/app/base.apk
WEB = Path(__file__).resolve().parent.parent / "web"
CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; connect-src 'self'; "
       "frame-src 'self' blob:; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")
SANDBOX = "sandbox; default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'"
OPEN = {"/static", "/api/login", "/api/login/status", "/api/health", "/favicon.ico"}
INBOX_ORDER = {"device": -1, "agent_input": 0, "task_input": 0, "blocked": 1, "task_review": 2, "agent_done": 3,
               "result": 4}


# helpers

def fail(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": {"code": code, "message": message}}, status=status)


def ok(data=None) -> web.Response:
    return web.json_response({"ok": True} if data is None else data, dumps=_dumps)


def _dumps(obj) -> str:
    return json.dumps(obj, default=str, ensure_ascii=False)


def ts(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


async def body(request: web.Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="expected JSON") from None
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(text="expected a JSON object")
    return data


def actor(request: web.Request) -> str:
    return "you" if request.get("device") else "?"


def https(request: web.Request) -> bool:
    """Whether the browser came over HTTPS: directly, or through Cloudflare (which reaches the hub over plain HTTP)."""
    return (request.secure or request.headers.get("X-Forwarded-Proto") == "https"
            or '"https"' in request.headers.get("Cf-Visitor", ""))


# the guard: who may do what

def host_ok(app: web.Application, host: str) -> bool:
    if host in app["hosts"]:
        return True
    name = host.split("]")[0] + "]" if host.startswith("[") else host.rsplit(":", 1)[0]
    return name in ("127.0.0.1", "localhost", "[::1]")


@web.middleware
async def guard(request: web.Request, handler):
    app, path = request.app, request.path
    if not host_ok(app, request.host):  # a page on another name that resolves here (DNS rebinding) gets nothing
        return fail(421, "wrong_host", "unknown host")
    try:
        if path.split("/", 2)[1:2] == ["static"] or path in OPEN:
            return await handler(request)
        if path == "/node" or path.startswith("/api/agent/"):
            name = auth.node_of(app["db"], request)
            if name is None:
                return fail(401, "unauthorized", "bad or missing node token")
            request["node"] = name
            return await handler(request)
        if app["dev"] and request.remote in auth.LOCAL and not auth.via_cloudflare(request):
            device = {"id": 0, "name": "this computer (dev mode)"}
        else:
            device = auth.device(app["db"], request)
        if device is None:
            if path.startswith("/api/"):
                return fail(401, "login", "log in first")
            return page("login.html")
        request["device"] = device
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.headers.get("X-Base") != "1":
                return fail(403, "forbidden", "missing X-Base header")
            origin = request.headers.get("Origin")
            if origin and origin not in app["origins"]:
                return fail(403, "forbidden", "cross-site request")
        return await handler(request)
    except NodeError as e:
        return fail(e.status, e.code, str(e))
    except (ValueError, TypeError) as e:
        return fail(400, "bad_request", str(e))
    except KeyError as e:
        return fail(404, "not_found", f"no such thing: {e}")


async def security_headers(request: web.Request, response: web.StreamResponse) -> None:
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("X-Frame-Options", "SAMEORIGIN")
    h.setdefault("Content-Security-Policy", request.app.get("csp", CSP))
    if request.path.startswith("/api/"):
        # never in a shared cache: Cloudflare's cache key ignores the login cookie, so whatever it kept of an answer
        # (a file, a step, a transcript) would go to anyone asking the same address. Files say "private" themselves.
        h.setdefault("Cache-Control", "no-store")


# pages

VERSIONED = re.compile(r"v[0-9a-f]{12}/")
RAW_PART = 8 * 1024 * 1024  # a file is streamed from its node in parts of this size


def web_version() -> str:
    """Changes with any file of the site (its name, date or size): the part of the static URLs that makes a new
    version of a script a new address."""
    h = hashlib.sha1()
    for p in sorted(WEB.rglob("*")):
        if p.is_file():
            st = p.stat()
            h.update(f"{p.relative_to(WEB).as_posix()}:{st.st_mtime_ns}:{st.st_size};".encode())
    return h.hexdigest()[:12]


def page(name: str) -> web.Response:
    """A page at / (the app, or the login form until the device is logged in), never kept by the browser, its scripts
    and styles at this version's addresses. Not a FileResponse: through Cloudflare, which drops the ETag, the
    browser's "changed since <the form's date>?" got a 304 for index.html (a few ms older than login.html), and the
    form came back after every login."""
    html = (WEB / name).read_bytes().replace(b'"/static/', f'"/static/v{web_version()}/'.encode())
    return web.Response(body=html, content_type="text/html", charset="utf-8", headers={"Cache-Control": "no-store"})


async def index(request: web.Request) -> web.StreamResponse:
    return page("index.html")


async def static(request: web.Request) -> web.StreamResponse:
    """The site's files. At a versioned address (/static/v<version>/js/app.js, as the pages give them, the modules'
    imports following) kept for good: a change is a new address. Cloudflare turns "no-cache" into four hours in the
    browser for .js and .css, so an unversioned script stayed stale after an update."""
    rel = request.match_info["path"]
    versioned = bool(VERSIONED.match(rel))
    p = (WEB / (rel[14:] if versioned else rel)).resolve()
    if WEB not in p.parents or not p.is_file():
        raise web.HTTPNotFound()
    headers = {"Cache-Control": "public, max-age=31536000, immutable" if versioned else "no-cache"}
    if p.suffix in TYPES:
        headers["Content-Type"] = TYPES[p.suffix]
    return web.FileResponse(p, headers=headers)


async def health(request: web.Request) -> web.Response:
    return ok({"ok": True, "version": __version__})


# login, devices

async def login(request: web.Request) -> web.Response:
    app = request.app
    ip = auth.client_ip(request)
    if app["limiter"].blocked(ip):
        return fail(429, "too_many", "too many wrong keys: wait a while")
    data = await body(request)
    if not auth.check_key(app["db"], str(data.get("key", "")).strip()):
        app["limiter"].fail(ip)
        app["db"].event(ip, "login_failed", "wrong key")
        return fail(401, "wrong_key", "wrong key")
    name = str(data.get("device") or "device").strip()[:80]
    db, agent = app["db"], request.headers.get("User-Agent", "")
    before = auth.device(db, request)
    if before is not None:
        # a device in already, logging in again: its new session replaces the one its cookie names, so a device is
        # listed once (not six "Windows · Firefox", all one browser)
        sid = auth.open_session(db, name, agent, ip)
        db.run("UPDATE devices SET revoked = ? WHERE id = ? AND revoked IS NULL", time.time(), before["id"])
        db.event("you", "login", name, data={"ip": ip})
        resp = ok()
    else:
        # a new device (none is added unless allowed):
        # the key opens nothing yet; it waits for an OK from a device in already, with a code to compare there
        auth.expire_waiting(db)
        old = auth.waiting(db, request)
        if old is not None:  # this browser asked already: its new ask replaces that one
            db.run("UPDATE devices SET revoked = ? WHERE id = ?", time.time(), old["id"])
        if db.one("SELECT COUNT(*) AS n FROM devices WHERE approved IS NULL AND revoked IS NULL")["n"] >= auth.WAITING_MAX:
            return fail(429, "too_many", "too many devices wait for an OK already: allow or refuse them first")
        sid = auth.open_session(db, name, agent, ip, waiting=True)
        d = db.one("SELECT id, code FROM devices WHERE sid = ?", auth.digest(sid))
        db.event(ip, "device_asks", f"{name}, code {d['code']}", data={"ip": ip, "device": d["id"]})
        resp = web.json_response({"waiting": True, "code": d["code"], "minutes": auth.WAITING // 60}, status=202)
    resp.set_cookie(auth.COOKIE, sid, max_age=auth.YEAR, httponly=True, samesite="Strict", secure=https(request), path="/")
    return resp


async def login_status(request: web.Request) -> web.Response:
    """Where this browser stands: in, waiting for an OK (with its code), or out (none, refused, or too late)."""
    db = request.app["db"]
    if auth.device(db, request) is not None:
        return ok({"state": "in"})
    w = auth.waiting(db, request)
    if w is not None:
        return ok({"state": "waiting", "code": w["code"], "name": w["name"],
                   "left": max(0, int(w["created"] + auth.WAITING - time.time()))})
    return ok({"state": "out"})


async def logout(request: web.Request) -> web.Response:
    d = request["device"]
    if d.get("id"):
        request.app["db"].run("UPDATE devices SET revoked = ? WHERE id = ?", time.time(), d["id"])
    resp = ok()
    resp.del_cookie(auth.COOKIE, path="/")
    return resp


async def devices(request: web.Request) -> web.Response:
    db = request.app["db"]
    auth.expire_waiting(db)
    rows = db.all("SELECT id, name, agent, ip, created, seen, revoked, approved, code FROM devices ORDER BY seen DESC")
    for r in rows:
        r["current"] = r["id"] == request["device"].get("id")
        r["waiting"] = r["approved"] is None and r["revoked"] is None
    return ok({"devices": rows})


async def allow(request: web.Request) -> web.Response:
    """A new device let in, from a device in already, once the user saw it shows the same code."""
    db, did = request.app["db"], int(request.match_info["id"])
    auth.expire_waiting(db)
    d = db.one("SELECT id, name FROM devices WHERE id = ? AND approved IS NULL AND revoked IS NULL", did)
    if d is None:
        return fail(404, "not_found", "no device waits under this number: allowed, refused, or it waited too long")
    db.run("UPDATE devices SET approved = ? WHERE id = ?", time.time(), did)
    db.event(actor(request), "device_allowed", d["name"], data={"device": did})
    return ok()


async def revoke(request: web.Request) -> web.Response:
    """A device logged out, or one waiting refused."""
    db, did = request.app["db"], int(request.match_info["id"])
    d = db.one("SELECT name, approved FROM devices WHERE id = ? AND revoked IS NULL", did)
    db.run("UPDATE devices SET revoked = ? WHERE id = ? AND revoked IS NULL", time.time(), did)
    if d is not None:
        db.event(actor(request), "device_refused" if d["approved"] is None else "device_revoked", d["name"],
                 data={"device": did})
    return ok()


# computers (nodes): added from the site, the token shown once, in the user's browser only

NODE_NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")


async def nodes_list(request: web.Request) -> web.Response:
    return ok({"nodes": request.app["nodes"].state()})


async def node_add(request: web.Request) -> web.Response:
    name = str((await body(request)).get("name", "")).strip().lower()
    if not NODE_NAME.fullmatch(name):
        raise ValueError("a name like work, home, laptop: lowercase letters, digits, dashes")
    db = request.app["db"]
    token = auth.new_token()
    db.run("INSERT INTO nodes (name, token, created) VALUES (?, ?, ?) ON CONFLICT(name) DO UPDATE SET token = excluded.token",
           name, auth.digest(token), time.time())
    old = request.app["nodes"].conns.get(name)
    if old is not None:  # a new token: the old connection's token is no longer valid
        await old.ws.close(message=b"token replaced")
    db.event("you", "node_add", name)
    hub = request.app["public"].replace("https://", "wss://").replace("http://", "ws://") + "/node"
    return ok({"name": name, "token": token, "hub": hub})


async def node_share(request: web.Request) -> web.Response:
    """The phone's switch in base: its files and git shared, or the phone a viewer only (see Nodes.sharing)."""
    name = request.match_info["name"]
    if name not in request.app["nodes"].names():
        raise KeyError(name)
    on = bool((await body(request)).get("on"))
    await request.app["nodes"].share(name, on)
    request.app["db"].event(actor(request), "node_share", f"{name}: {'sharing' if on else 'not sharing'}")
    return ok({"name": name, "sharing": on})


async def node_remove(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    db = request.app["db"]
    db.run("DELETE FROM nodes WHERE name = ?", name)
    request.app["nodes"].snapshots.pop(name, None)
    request.app["nodes"].git.pop(name, None)
    conn = request.app["nodes"].conns.get(name)
    if conn is not None:
        await conn.ws.close(message=b"removed")
    db.event("you", "node_remove", name)
    return ok()


# what the site shows

def projects(app: web.Application) -> list[dict]:
    f = app["projects_file"]
    m = f.stat().st_mtime if f.exists() else 0
    cached = app["cache"].get("projects")
    if not cached or cached[0] != m:
        cached = (m, proj.load(f))
        app["cache"]["projects"] = cached
    return cached[1]


def sessions(app: web.Application) -> list[dict]:
    nodes, ps, out = app["nodes"], projects(app), []
    for name, snap in list(nodes.snapshots.items()):
        online, home = nodes.online(name), snap.get("home")
        for s in snap.get("sessions") or []:
            s = dict(s, node=name)
            s["project"] = (proj.project_of(ps, name, s.get("cwd", ""), s.get("name", ""), home, s.get("title", ""))
                            or proj.guess_id(s.get("cwd", "")))
            if not online:
                s["status"] = "offline"
            s["at"] = ts(s.get("last_at")) or s.get("mtime")
            out.append(s)
    out.sort(key=lambda s: -(s.get("at") or 0))
    return out


def find_session(app: web.Application, node: str | None = None, sid: str | None = None,
                 name: str | None = None) -> dict | None:
    for s in sessions(app):
        if node and s["node"] != node:
            continue
        if (sid and s["id"] == sid) or (name and s.get("name") == name):
            return s
    return None


def inbox(app: web.Application) -> list[dict]:
    db, items = app["db"], []
    for s in sessions(app):
        base = {"at": s.get("at"), "node": s["node"], "session": s["id"], "name": s.get("title") or s.get("name"),
                "project": s["project"], "text": s.get("said", ""), "pane": s.get("pane")}
        if s["status"] == "input":
            items.append(base | {"kind": "agent_input"})
        elif s["status"] == "done":
            items.append(base | {"kind": "agent_done", "key": f"done:{s['node']}:{s['id']}:{s.get('last_at', '')}"})
    for t in db.all("SELECT * FROM tasks WHERE status IN ('input', 'review') ORDER BY updated DESC"):
        if t["status"] == "input":
            t["asked"] = asked(db, t)
        # a task to review shows what its agent says it did, not what it set out to do (its plan, shown above
        # Approve, read as a plan to approve)
        said = reported(db, t) if t["status"] == "review" else ""
        items.append({"kind": f"task_{t['status']}", "at": t["updated"], "project": t["project"], "task": t,
                      "name": t["agent"], "node": t["node"], "text": said or t["body"] or t["title"]})
    for r in db.reports():
        if r["blocked"]:
            items.append({"kind": "blocked", "at": r["at"], "project": r["project"], "name": r["agent"],
                          "node": r["node"], "text": r["blocked"],
                          "key": f"blocked:{r['project']}:{r['node']}:{r['agent']}:{r['at']}"})
    for e in db.events(kinds=("result",), since=time.time() - 3 * 86400, limit=30):
        items.append(result_item(e))
    # a new device asking to log in: first of all, to allow or refuse (and a warning, if it is not the user's)
    auth.expire_waiting(db)
    for d in db.all("SELECT id, name, agent, ip, created, code FROM devices WHERE approved IS NULL AND revoked IS NULL"):
        items.append({"kind": "device", "at": d["created"], "device": d, "key": f"device:{d['id']}",
                      "text": f"from {d['ip']}"})
    for i in items:
        i["log"] = log_key(i)
    db.log_inbox(items)  # its history keeps each one, dismissed or not
    seen = db.seen([i["key"] for i in items if i.get("key")])
    items = [i for i in items if i.get("key") not in seen]
    items.sort(key=lambda i: (INBOX_ORDER[i["kind"]], -(i.get("at") or 0)))
    return items


def result_item(e: dict) -> dict:
    return {"kind": "result", "at": e["at"], "project": e["project"], "name": e["actor"], "text": e["body"],
            "data": e["data"], "key": f"result:{e['id']}", "id": e["id"]}


def log_key(i: dict) -> str:
    """An inbox item's key in its history: its own when it can be dismissed (a session finished, a blocker, a
    result), else what makes it one moment: a session waiting since then, a task at that status since its change."""
    if i.get("key"):
        return i["key"]
    if i["kind"] == "agent_input":
        return f"input:{i['node']}:{i['session']}:{i.get('at') or ''}"
    return f"{i['kind']}:{i['task']['id']}:{i['task']['updated']}"


def backfill_inbox_log(app: web.Application) -> None:
    """The inbox's history was added later: what came before is rebuilt from what base kept, once per start (each
    item once, by its key). Results and the questions asked through base whole; the "finished" messages the user
    dismissed by their session and time only, as their texts were not kept: Read opens their sessions."""
    db = app["db"]
    names = {s["id"]: s.get("title") or s.get("name")
             for snap in app["nodes"].snapshots.values() for s in snap.get("sessions") or []}
    items = [result_item(e) | {"log": f"result:{e['id']}"} for e in db.events(kinds=("result",), limit=1000)]
    for e in db.events(kinds=("ask",), limit=1000):
        t = db.task(e["task"]) if e["task"] else None
        if t is not None and t["status"] == "input":
            continue  # still waiting for the user: kept as the inbox shows it
        items.append({"kind": "task_input", "at": e["at"], "project": e["project"], "name": e["actor"],
                      "task": t or {"id": e["task"], "title": e["body"]}, "text": e["body"], "log": f"ask:{e['id']}"})
    for r in db.all("SELECT key, at FROM seen WHERE key LIKE 'done:%'"):
        parts = r["key"].split(":", 3)
        if len(parts) == 4:
            items.append({"kind": "agent_done", "at": ts(parts[3]) or r["at"], "node": parts[1], "session": parts[2],
                          "name": names.get(parts[2]) or parts[2][:8], "text": "", "key": r["key"], "log": r["key"],
                          "untold": True})
    db.log_inbox(items)


async def inbox_history(request: web.Request) -> web.Response:
    """Everything the inbox showed, newest first, as it was then (in case something was dismissed too
    fast): whether it is still there, when it was dismissed, and how many words the user gave a result."""
    app, db, q = request.app, request.app["db"], request.query
    limit = min(int(q.get("limit", 50)), 200)
    items = db.inbox_log(float(q["before"]) if q.get("before") else None, limit + 1)
    more = len(items) > limit
    items = items[:limit]
    now = {i["log"] for i in inbox(app)}
    seen = db.seen_at([i["key"] for i in items if i.get("key")])
    for i in items:
        i["current"] = i["log"] in now
        i["dismissed"] = seen.get(i.get("key"))
        if i["kind"] == "result":
            i["comments"] = len(db.comments(f"result:{i['id']}"))
    return ok({"items": items, "more": more})


async def overview(request: web.Request) -> web.Response:
    app = request.app
    db = app["db"]
    counts = {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")}
    # the account's limits (one account on every computer): from whichever node's status lines said it last
    said = [s for s in app["nodes"].snapshots.values() if s.get("limits")]
    last = max(said, key=lambda s: s.get("limits_at") or 0, default=None)
    asked = [s for s in app["nodes"].snapshots.values() if s.get("plan")]  # as /usage shows them, Fable's included
    plan = max(asked, key=lambda s: s.get("plan_at") or 0, default=None)
    return ok({"me": request["device"], "version": __version__, "web": web_version(), "nodes": app["nodes"].state(),
               "sessions": sessions(app), "inbox": inbox(app), "counts": counts, "labels": LABELS,
               "limits": {"windows": last["limits"], "at": last.get("limits_at")} if last else None,
               "plan": {"windows": plan["plan"], "at": plan.get("plan_at")} if plan else None,
               "statuses": STATUSES, "projects": [{k: p[k] for k in ("id", "name", "area")} for p in projects(app)]})


async def seen(request: web.Request) -> web.Response:
    key = str((await body(request)).get("key", ""))[:300]
    if key:
        request.app["db"].mark_seen(key)
    return ok()


async def events(request: web.Request) -> web.Response:
    q = request.query
    return ok({"events": request.app["db"].events(project=q.get("project") or None, limit=min(int(q.get("limit", 100)), 500))})


# tasks

def files_href(nodes: Nodes | None, prefer: list[str | None], path: str, cwd: str | None = None) -> str | None:
    """Files' link to a path written in a task, a comment or a transcript, when it lies in a folder a computer shares:
    that of the task's or comment's computer first (a ~ is its home), then the others. A relative path is read from
    cwd, the folder of the session that wrote it, on its computer (prefer's first); without one, no link."""
    if nodes is None:
        return None
    names = [n for n in prefer if n]
    if path.startswith("~") and path != "~" and path[1] not in "/\\":
        return None  # ~someone: another account's home
    if not (path.startswith(("/", "~")) or proj.windows(path)):
        if not cwd or not names:
            return None
        path, names = proj.absolute(path, cwd), names[:1]
    else:
        names += sorted(nodes.snapshots)
    for name in dict.fromkeys(names):
        snap = nodes.snapshots.get(name) or {}
        if not nodes.sharing(name):
            continue
        p = path
        if p.startswith("~"):
            if not snap.get("home"):
                continue
            p = proj.absolute(p[2:], snap["home"]) if len(p) > 1 else snap["home"]
        where = locate(snap, (ntpath if proj.windows(p) else posixpath).normpath(p))  # out/../x is x, inside or not
        if where:
            parts = ["files", name, where[0], *[x for x in where[1].split("/") if x]]
            return "#" + "/".join(quote(x, safe="") for x in parts)
    return None


def task_view(db: DB, t: dict, nodes: Nodes | None = None) -> dict:
    t = dict(t)
    files = lambda *on: (lambda p: files_href(nodes, [*on, t.get("node")], p))  # noqa: E731
    t["html"] = markdown(t["body"], files=files())
    t["subtasks"] = db.all("SELECT * FROM tasks WHERE parent = ? ORDER BY rank, id", t["id"])
    t["comments"] = [c | {"html": markdown(c["body"], files=files((c.get("session") or "").split("/")[0]))}
                     for c in db.comments(f"task:{t['id']}")]
    # its results, each with its page or file to open (else nothing on a task to click to reach them)
    t["results"] = []
    for e in db.events(task=t["id"], kinds=("result",), limit=50):
        r = result_view(db, e, nodes)
        if r.get("node") and r.get("root") and nodes is not None and not nodes.sharing(r["node"]):
            r["root"] = None
        t["results"].append(r)
    t["events"] = db.events(task=t["id"], limit=50)
    t["related"] = related_view(db, t["id"])
    t["asked"] = asked(db, t)
    return t


def asked(db: DB, t: dict) -> bool:
    """Whether a task in Needs you waits on a question asked through base (ask_user), not on a step only the user
    can take that its agent put there itself: those are done, not answered (a step shown with Answer and Comment
    reads as a question, and Comment as Done). Asked: the last question on it came
    after it last moved to input, in the events' order (their ids: two of them can share a time on Windows). A task
    with no history at all counts as asked, as every one did before."""
    if t["status"] != "input":
        return False
    entered = ask = 0
    for e in db.all("SELECT id, kind, data FROM events WHERE task = ? AND kind IN ('task_add', 'task_status', 'ask')",
                    t["id"]):
        if e["kind"] == "ask":
            ask = max(ask, e["id"])
        else:
            d = json.loads(e["data"]) if e["data"] else {}
            if d.get("to", d.get("status")) == "input":  # task_status has from/to, task_add its first status
                entered = max(entered, e["id"])
    return ask >= entered


def reported(db: DB, t: dict) -> str:
    """What was said of a task since it was last handed over for review: the note its agent leaves with the move
    ("Done, commit ...: what was checked", written in the same call), the latest if more came. Notes from before
    the move were said of work still in progress: none since, and it is empty. In the events' order, as asked()."""
    said = ""
    for e in db.all("SELECT kind, body, data FROM events WHERE task = ? AND kind IN ('task_add', 'task_status', 'note') "
                    "ORDER BY id", t["id"]):
        if e["kind"] == "note":
            said = e["body"]
            continue
        d = json.loads(e["data"]) if e["data"] else {}
        if d.get("to", d.get("status")) == "review":  # task_status has from/to, task_add its first status
            said = ""
    return said


def related_view(db: DB, tid: int) -> list[dict]:
    """The tasks linked to one: what its agent and the user see of each."""
    out = []
    for x in db.related(tid):
        r = db.task(x)
        if r is not None:
            out.append({k: r[k] for k in ("id", "title", "status", "agent", "node", "project")})
    return out


async def tasks_list(request: web.Request) -> web.Response:
    db = request.app["db"]
    links = db.links()
    tasks = [t | {"related": links.get(t["id"], [])} for t in db.tasks(request.query.get("project") or None)]
    return ok({"tasks": tasks, "labels": LABELS, "statuses": STATUSES})


# tasks linked as related: their agents keep both in mind, tell each other how each one evolves, and find
# solutions that help both rather than conflict

def named(t: dict) -> str:
    return f"#{t['id']} \"{t['title']}\""


def live_of(app: web.Application, t: dict) -> dict | None:
    """The live session of a task's agent, where base can type."""
    if not t.get("agent"):
        return None
    s = find_session(app, node=t.get("node"), name=t["agent"]) or find_session(app, name=t["agent"])
    return s if s and s.get("pane") and s["status"] != "offline" else None


async def tell_link(app: web.Application, a: dict, b: dict) -> tuple[list[str], list[str]]:
    """Two tasks just linked: each one's agent told what the other is and how to work with it in mind; once, when
    one session holds both. Where it went, and why not where it could not."""
    told, missed = [], []
    sa, sb = live_of(app, a), live_of(app, b)
    ask = ("Work on each with the other in mind: what you find or build for one may serve the other, and nothing "
           "done for one should undo the other.")
    if sa and sb and sa["id"] == sb["id"]:
        plan = [(sa, f"[base] The user linked your tasks {named(a)} and {named(b)}: they are related. {ask}")]
    else:
        plan = []
        for s, mine, other in ((sa, a, b), (sb, b, a)):
            if not mine.get("agent"):
                continue
            if s is None:
                missed.append(f"{mine['agent']} has no live session for #{mine['id']}")
                continue
            whose = f", {other['agent']}'s" if other.get("agent") else ""
            about = " ".join((other.get("body") or "").split())[:400]
            plan.append((s, f"[base] The user linked your task {named(mine)} with task {named(other)}{whose}: they are "
                            f"related.{f' It is about: {about}' if about else ''} {ask} The notes you add to "
                            f"#{mine['id']} on base reach the other task's agent, and base tells you of its changes; "
                            f"get_task {other['id']} reads it whole."))
    for s, text in plan:
        try:
            await app["nodes"].call(s["node"], "sessions.prompt", timeout=30, pane=s["pane"], text=text)
            told.append(f"{s['node']}/{s.get('name') or s['id'][:8]}")
        except NodeError as e:
            missed.append(str(e))
    return told, missed


async def tell_linked(app: web.Application, t: dict, what: str, source: str | None) -> None:
    """What an agent just did on a task, told to the agents of the tasks linked to it, never to the session it came
    from; at most once in two minutes for one task and one session (the rest stays on the board): their answers
    are notes, which come back the same way, and must not ping-pong."""
    now = time.time()
    for other in related_view(app["db"], t["id"]):
        s = live_of(app, other)
        if s is None or source == f"{s['node']}/{s['id']}":
            continue
        key = (s["id"], t["id"])
        if now - app["linked_told"].get(key, 0) < 120:
            continue
        app["linked_told"][key] = now
        text = (f"[base] On task {named(t)}, linked to your task {named(other)}: {what} Keep #{other['id']} in step "
                f"with it. No need to answer; if it changes something for #{t['id']}, add a note to #{other['id']}.")
        try:
            await app["nodes"].call(s["node"], "sessions.prompt", timeout=30, pane=s["pane"], text=text)
        except NodeError as e:
            log.info("not told of task #%s: %s", t["id"], e)


def in_background(app: web.Application, job) -> None:
    """A job the request does not wait for: an agent's report answers at once (its MCP call gives up after 10 s, and
    typing into another session waits for it to start)."""
    task = asyncio.get_running_loop().create_task(job)
    app["background"].add(task)
    task.add_done_callback(app["background"].discard)


async def task_link(request: web.Request) -> web.Response:
    app, db = request.app, request.app["db"]
    t = db.task(int(request.match_info["id"]))
    other = db.task(int((await body(request)).get("other") or 0))
    if t is None or other is None:
        raise KeyError("task")
    db.link_tasks(t["id"], other["id"])
    for x, y in ((t, other), (other, t)):
        db.event("you", "task_link", f"linked to #{y['id']}", x["project"], x["id"], {"other": y["id"]})
    told, missed = await tell_link(app, t, other)
    return ok({"task": task_view(db, t, request.app["nodes"]), "told": told, "warning": "; ".join(missed) or None})


async def task_unlink(request: web.Request) -> web.Response:
    db = request.app["db"]
    t = db.task(int(request.match_info["id"]))
    other = int(request.match_info["other"])
    if t is None:
        raise KeyError("task")
    if db.unlink_tasks(t["id"], other):
        db.event("you", "task_unlink", f"unlinked from #{other}", t["project"], t["id"], {"other": other})
    return ok({"task": task_view(db, t, request.app["nodes"])})


async def task_add(request: web.Request) -> web.Response:
    d = await body(request)
    project, title = str(d.get("project", "")).strip(), str(d.get("title", "")).strip()
    if not proj.ID.fullmatch(project) or not title:
        raise ValueError("a task needs a project and a title")
    tid = request.app["db"].add_task(project, title, actor(request), body=str(d.get("body", "")),
                                     status=d.get("status") or "todo", parent=d.get("parent"),
                                     node=d.get("node"), agent=d.get("agent"))
    return ok({"id": tid})


async def task_get(request: web.Request) -> web.Response:
    db = request.app["db"]
    tid = int(request.match_info["id"])
    t = db.task(tid)
    if t is None:
        gone = deleted_task(db, tid)
        if gone is None:
            raise KeyError("task")
        return ok(gone)
    return ok(task_view(db, t, request.app["nodes"]))


def deleted_task(db: DB, tid: int) -> dict | None:
    """A task deleted from the board, as it was then (its task_delete event keeps it), to reread: its
    comments and history stay under its id."""
    for e in db.events(task=tid, kinds=("task_delete",), limit=1):
        t = (e["data"] or {}).get("task")
        if t:
            return task_view(db, t) | {"deleted": e["at"], "gone": (e["data"] or {}).get("subtasks") or []}
    return None


async def task_history(request: web.Request) -> web.Response:
    """The board's history (to reread all that was done): every task, done and deleted ones
    too, newest activity first (a change or a comment), each with its latest comment."""
    db, q = request.app["db"], request.query
    project = q.get("project") or None
    rows = db.task_history(project)
    for e in db.events(project=project, kinds=("task_delete",), limit=1000):
        t = (e["data"] or {}).get("task")
        if t and db.task(t["id"]) is None:
            cs = db.comments(f"task:{t['id']}")
            rows.append(t | {"deleted": e["at"], "last": e["at"], "ncomments": len(cs),
                             "latest": {k: cs[-1][k] for k in ("id", "at", "actor", "body")} if cs else None})
    rows.sort(key=lambda t: -t["last"])
    if q.get("before"):
        rows = [t for t in rows if t["last"] < float(q["before"])]
    limit = min(int(q.get("limit", 50)), 200)
    return ok({"tasks": rows[:limit], "more": len(rows) > limit})


async def task_patch(request: web.Request) -> web.Response:
    db = request.app["db"]
    d = await body(request)
    t = db.update_task(int(request.match_info["id"]), actor(request),
                       **{k: d.get(k) for k in ("title", "body", "status", "project", "agent", "node", "rank")})
    return ok(task_view(db, t, request.app["nodes"]))


async def task_delete(request: web.Request) -> web.Response:
    db = request.app["db"]
    t = db.task(int(request.match_info["id"]))
    if t is None:
        raise KeyError("task")
    subtasks = [s["title"] for s in db.all("SELECT title FROM tasks WHERE parent = ? ORDER BY rank, id", t["id"])]
    db.run("DELETE FROM tasks WHERE id = ?", t["id"])
    # kept whole, for the board's history: a task deleted by mistake can still be reread
    db.event(actor(request), "task_delete", t["title"], t["project"], t["id"], {"task": t, "subtasks": subtasks})
    return ok()


async def tell(app: web.Application, t: dict, text: str) -> tuple[str, str]:
    """Types a message into the session of the agent a task belongs to; returns where it went, and that session as
    node/id."""
    if not t.get("agent"):
        raise NodeError("no_agent", "this task has no agent", 409)
    where, _, link = await type_into(app, text, t["agent"], node=t.get("node"))
    return where, link


async def type_into(app: web.Application, text: str, name: str, node: str | None = None,
                    sid: str | None = None) -> tuple[str, dict, str]:
    """A message typed into an agent's live session: the one with that id, else the one of that name on that
    computer, else anywhere. Where it went, what its computer saw (whether a turn started on it), and that session
    as node/id."""
    s = ((sid and find_session(app, node=node, sid=sid)) or find_session(app, node=node, name=name)
         or find_session(app, name=name))
    if s is None or not s.get("pane") or s["status"] == "offline":
        raise NodeError("no_session", f"{name} has no live session base can type into", 409)
    r = await app["nodes"].call(s["node"], "sessions.prompt", timeout=30, pane=s["pane"], text=text)
    return f"{s['node']}/{s.get('name') or s['id'][:8]}", r if isinstance(r, dict) else {}, f"{s['node']}/{s['id']}"


# results

def result_event(db: DB, eid: int) -> dict:
    e = db.one("SELECT * FROM events WHERE id = ? AND kind = 'result'", eid)
    if e is None:
        raise KeyError("result")
    e["data"] = json.loads(e["data"]) if e["data"] else {}
    return e


def result_view(db: DB, e: dict, nodes: Nodes | None = None) -> dict:
    d = e["data"] or {}
    files = lambda p: files_href(nodes, [d.get("node")], p)  # noqa: E731
    return {"id": e["id"], "at": e["at"], "title": e["body"], "agent": e["actor"], "project": e["project"],
            "task": e["task"], **{k: d.get(k) for k in ("node", "root", "rel", "path", "url", "note")},
            "comments": [c | {"html": markdown(c["body"], files=files)} for c in db.comments(f"result:{e['id']}")]}


def results_for(app: web.Application, node: str, root: str, path: str) -> list[dict]:
    """The results posted with a file, newest first: Files shows the latest above it, to comment on. The same file
    may be reached through another shared folder (a computer's home and its projects): compared by its full path."""
    db, base = app["db"], None
    for r in (app["nodes"].snapshots.get(node) or {}).get("roots") or []:
        if r["name"] == root:
            base = r["path"]
    out = []
    for e in db.events(kinds=("result",), limit=300):
        d = e["data"] or {}
        if d.get("node") != node or not (d.get("root") or d.get("path")):
            continue
        if (d.get("root") == root and d.get("rel") == path) or (base and d.get("path")
                                                                and proj.same(d["path"], f"{base}/{path}")):
            out.append(result_view(db, e, app["nodes"]))
    return out


FEEDBACK = "[base] The user's feedback on your result"


def thread_of(db: DB, e: dict) -> list[dict]:
    """The results a result follows up, oldest first, itself last (commenting on work-pipeline's revised plot, the
    user saw neither their words on the first one nor its answer). Going back: the latest earlier result of the
    same agent on the same computer that shows the same thing, whose feedback from the user was delivered between
    it and the later one."""
    told: dict[int, list[float]] = {}
    for c in db.all("SELECT target, at FROM comments WHERE target LIKE 'result:%' AND actor = 'you' AND sent IS NOT NULL"):
        told.setdefault(int(c["target"].split(":", 1)[1]), []).append(c["at"])
    earlier = [x for x in db.events(kinds=("result",), limit=500) if x["id"] in told]  # newest first
    chain = [e]
    while True:
        cur = chain[-1]
        node = (cur["data"] or {}).get("node")
        prev = next((p for p in earlier if p["at"] < cur["at"] and p["actor"] == cur["actor"]
                     and (p["data"] or {}).get("node") == node and all(p["id"] != x["id"] for x in chain)
                     and same_result(p, cur) and any(p["at"] < t < cur["at"] for t in told[p["id"]])), None)
        if prev is None:
            return chain[::-1]
        chain.append(prev)


def same_result(a: dict, b: dict) -> bool:
    """Two results of one thread show the same thing: the same file (an agent remakes a plot in place) or page, or
    the same title but for a last "(…)", as "(revised)" or "(v2)". Not merely the same agent: work-pipeline's
    residuals showed under its model comparison, the user's words on the comparison with them."""
    da, db_ = a["data"] or {}, b["data"] or {}
    if da.get("path") and db_.get("path") and proj.same(da["path"], db_["path"]):
        return True
    if da.get("url") and da.get("url") == db_.get("url"):
        return True
    stem = lambda s: re.sub(r"\s*\([^()]*\)\s*$", "", s or "").strip().lower()  # noqa: E731
    return bool(stem(a["body"])) and stem(a["body"]) == stem(b["body"])


def thread_view(db: DB, chain: list[dict], nodes: Nodes | None = None) -> list[dict]:
    """A thread in time order: each result, the user's words on it, the agent's answers; an answer once, when two
    messages went into one turn of its (one of them sent twice)."""
    items, said = [], set()
    for x in chain:
        d = x["data"] or {}
        files = lambda p, on=d.get("node"): files_href(nodes, [on], p)  # noqa: E731
        items.append({"t": "result", "id": x["id"], "at": x["at"], "title": x["body"], "agent": x["actor"],
                      **{k: d.get(k) for k in ("node", "root", "rel", "path", "url", "note", "session")}})
        cs = db.comments(f"result:{x['id']}")
        answered = {c["reply_to"] for c in cs if c["reply_to"]}
        for c in cs:
            if c["reply_to"]:
                if c["body"] in said:
                    continue
                said.add(c["body"])
            items.append(c | {"t": "answer" if c["reply_to"] else "comment", "html": markdown(c["body"], files=files),
                              "answered": c["id"] in answered})
    items.sort(key=lambda i: i["at"])
    return items


async def fetch_answers(app: web.Application, chain: list[dict]) -> None:
    """The agent's answer to each of the user's delivered words in a thread not answered yet: the end of the turn they
    started, or came into while it worked, read from its session's transcript; kept once that turn is over."""
    db = app["db"]
    for x in chain:
        d = x["data"] or {}
        cs = db.comments(f"result:{x['id']}")
        answered = {c["reply_to"] for c in cs if c["reply_to"]}
        todo = [c for c in cs if c["actor"] == "you" and c["sent"] and c["id"] not in answered]
        if not todo:
            continue
        node, name = todo[-1]["sent"].split("/", 1)
        live = (d.get("session") and find_session(app, node=node, sid=d["session"])) or find_session(app, node=node, name=name)
        sid = d.get("session") or (live or {}).get("id")
        if not sid:
            continue
        try:
            v = await app["nodes"].call(node, "sessions.transcript", timeout=30, session=sid, mode="conversation",
                                        before=None, limit=40, sub=None)
        except NodeError:
            continue  # its computer is away: no answer shown for now
        turns = v.get("turns") or []
        for c in todo:
            want = " ".join(c["body"].split())[:60]
            for k, t in enumerate(turns):
                said = [(t.get("prompt") or {}).get("text") or ""]
                said += [it.get("text") or "" for it in t.get("items") or [] if it.get("t") == "user"]
                if not any(FEEDBACK in s and want in " ".join(s.split()) for s in said):
                    continue
                running = k == len(turns) - 1 and live is not None and live["status"] in ("working", "input")
                if t.get("final") and not running:
                    db.comment(f"result:{x['id']}", x["actor"], t["final"], reply_to=c["id"],
                               at=ts(t.get("end")) or c["at"] + 1, session=f"{node}/{sid}")
                break


async def result_get(request: web.Request) -> web.Response:
    app, db = request.app, request.app["db"]
    e = result_event(db, int(request.match_info["id"]))
    chain = thread_of(db, e)
    await fetch_answers(app, chain)
    return ok(result_view(db, e, app["nodes"]) | {"thread": thread_view(db, chain, app["nodes"])})


async def result_comment(request: web.Request) -> web.Response:
    """The user's feedback on a result, typed into the session that posted it with what it is about: the result's
    title, its file or page (from the inbox, to iterate with the agent that made it). Kept with the result; once
    delivered, the result leaves the inbox, as a question answered does."""
    app, db = request.app, request.app["db"]
    e = result_event(db, int(request.match_info["id"]))
    text = str((await body(request)).get("body", "")).strip()
    if not text:
        raise ValueError("empty")
    d = e["data"]
    about = d.get("path") or d.get("url")
    msg = f"{FEEDBACK} \"{e['body']}\"" + (f" ({about})" if about else "") + f": {text}"
    sent, warning, link = None, None, None
    try:
        sent, r, link = await type_into(app, msg, e["actor"], node=d.get("node"), sid=d.get("session"))
        if r.get("stalled") and not r.get("started"):
            warning = f"typed into {sent}, but it has not started on it: look at its screen"
    except NodeError as err:
        warning = str(err)
    db.comment(f"result:{e['id']}", "you", text, sent, session=link)
    db.event("you", "comment", text[:300], e["project"], e["task"], {"sent": sent, "result": e["id"]})
    if sent:
        db.mark_seen(f"result:{e['id']}")
    return ok({"result": result_view(db, e, app["nodes"]) | {"thread": thread_view(db, thread_of(db, e), app["nodes"])},
               "sent": sent,
               "warning": warning})


async def task_comment(request: web.Request) -> web.Response:
    """A comment, an answer (to a question that needs the user), a step of theirs done, or a review verdict; sent to
    the task's agent if asked. A step done goes to its agent only with a note: done alone, nothing is typed anywhere."""
    app, db = request.app, request.app["db"]
    t = db.task(int(request.match_info["id"]))
    if t is None:
        raise KeyError("task")
    d = await body(request)
    text = str(d.get("body", "")).strip()
    kind = d.get("kind") or "comment"  # comment, comment-send, answer, done, approve, changes
    if kind == "comment-send":
        kind, d["send"] = "comment", True
    status = {"answer": "doing", "done": "done", "approve": "done", "changes": "doing"}.get(kind)
    if not text and kind not in ("approve", "done"):
        raise ValueError("empty")
    sent, warning, link = None, None, None
    if text:
        head = {"answer": "The user's answer", "changes": "The user reviewed it and asks for changes",
                "comment": "The user's comment"}.get(kind, "The user")
        say = (f"[base] The user marked task #{t['id']} \"{t['title']}\" done: {text}" if kind == "done"
               else f"[base] {head} on task #{t['id']} \"{t['title']}\": {text}")
        if d.get("send") or kind in ("answer", "changes") or (kind == "done" and t.get("agent")):
            try:
                sent, link = await tell(app, t, say)
            except NodeError as e:
                warning = str(e)
        db.comment(f"task:{t['id']}", "you", text, sent, session=link)
        db.event("you", kind, text[:300], t["project"], t["id"], {"sent": sent})
    if status:
        t = db.update_task(t["id"], "you", status=status)
    return ok({"task": task_view(db, t, request.app["nodes"]), "sent": sent, "warning": warning})


# agents

async def transcript(request: web.Request) -> web.Response:
    q, m = request.query, request.match_info
    before = q.get("before")
    v = await request.app["nodes"].call(m["node"], "sessions.transcript", timeout=240, session=m["sid"],
                                        mode=q.get("mode", "results"), before=int(before) if before else None,
                                        limit=min(int(q.get("limit", 20)), 200), sub=q.get("sub") or None)
    # the files it names open in Files (its replies' file and folder names to click), the paths it writes relative
    # to its folder too; in words sent to it (yours, another session's), whole paths only
    nodes, node, cwd = request.app["nodes"], m["node"], v.get("cwd") or ""
    own = lambda p: files_href(nodes, [node], p, cwd)  # noqa: E731
    sent = lambda p: files_href(nodes, [node], p)  # noqa: E731
    for t in v["turns"]:
        t["final_html"] = markdown(t["final"], files=own) if t["final"] else ""
        p = t.get("prompt") or {}
        if p.get("kind") in ("user", "peer", "notification", "task") and p.get("text"):
            # the user's words in Markdown too (their `code` showed as is)
            p["html"] = markdown(p["text"], breaks=True, files=sent)
        for it in t["items"]:
            if it["t"] in ("text", "recap", "summary"):
                it["html"] = markdown(it["text"], files=own)
            elif it["t"] in ("user", "peer"):
                it["html"] = markdown(it["text"], breaks=True, files=sent)
    return ok(v)


async def step(request: web.Request) -> web.Response:
    """One step of a transcript unfolded: what the tool was given and what it gave back."""
    q, m = request.query, request.match_info
    return ok(await request.app["nodes"].call(m["node"], "sessions.step", timeout=60, session=m["sid"],
                                              id=q.get("id", ""), sub=q.get("sub") or None))


async def agent_image(request: web.Request) -> web.Response:
    """An image for a reply, kept on the session's computer: the reply names it by its path there."""
    node = request.match_info["node"]
    r = await request.app["nodes"].call(node, "sessions.image", timeout=60, data=str((await body(request)).get("data", "")))
    request.app["db"].event("you", "image", r.get("path", ""), data={"node": node})
    return ok(r)


async def agent_attach(request: web.Request) -> web.Response:
    """Any file for a message (a PDF, a deck, a table), kept on the session's computer under its own name: the message
    names it by its path there. In pieces, a request being at most 16 MB: the node's answer to one names the file
    (part) for the next, the last one's gives its path."""
    node = request.match_info["node"]
    if "sessions.attach" not in ((request.app["nodes"].snapshots.get(node) or {}).get("features") or []):
        return fail(409, "unknown", f"{node} runs an older base: it takes images only until it is updated")
    b = await body(request)
    offset = b.get("offset", 0)
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        return fail(400, "bad_request", "offset: a number of bytes")
    r = await request.app["nodes"].call(node, "sessions.attach", timeout=120, filename=str(b.get("name", "")),
                                        data=str(b.get("data", "")), offset=offset, last=bool(b.get("last", True)),
                                        part=str(b.get("part") or ""))
    if r.get("path"):
        request.app["db"].event("you", "file", r["path"], data={"node": node})
    return ok(r)


async def subagents(request: web.Request) -> web.Response:
    m = request.match_info
    return ok({"subagents": await request.app["nodes"].call(m["node"], "sessions.subagents", session=m["sid"])})


def live_session(request: web.Request) -> dict:
    m = request.match_info
    s = find_session(request.app, node=m["node"], sid=m["sid"])
    if s is None or not s.get("pane") or s["status"] == "offline":
        raise NodeError("no_session", "this session is not live in a herdr pane", 409)
    return s


async def prompt(request: web.Request) -> web.Response:
    s = live_session(request)
    text = str((await body(request)).get("text", "")).strip()
    r = await request.app["nodes"].call(s["node"], "sessions.prompt", timeout=30, pane=s["pane"], text=text)
    request.app["db"].event("you", "prompt", text[:300], s["project"], data={"to": f"{s['node']}/{s.get('name')}"})
    return ok({"result": r})


async def screen(request: web.Request) -> web.Response:
    s = live_session(request)
    text = await request.app["nodes"].call(s["node"], "sessions.screen", pane=s["pane"],
                                           lines=int(request.query.get("lines", 60)))
    return ok({"text": text})


async def keys(request: web.Request) -> web.Response:
    s = live_session(request)
    ks = (await body(request)).get("keys") or []
    r = await request.app["nodes"].call(s["node"], "sessions.keys", pane=s["pane"], keys=ks)
    request.app["db"].event("you", "keys", " ".join(map(str, ks)), s["project"],
                            data={"to": f"{s['node']}/{s.get('name')}"})
    return ok({"result": r})


async def agent_mode(request: web.Request) -> web.Response:
    """A session's permission mode, read from its screen; posted, switched (Manual, Auto, Plan, Accept edits)."""
    s = live_session(request)
    target = (await body(request)).get("mode") if request.method == "POST" else None
    r = await request.app["nodes"].call(s["node"], "sessions.mode", timeout=30, pane=s["pane"], target=target)
    if target:
        request.app["db"].event("you", "mode", f"{target}: now {r.get('mode')}", s["project"],
                                data={"to": f"{s['node']}/{s.get('name')}"})
    return ok(r)


async def agent_command(request: web.Request) -> web.Response:
    """/model or /effort typed into a session (the node takes only its known aliases and levels)."""
    s = live_session(request)
    d = await body(request)
    name, value = str(d.get("name", "")), str(d.get("value", ""))
    # what=, not name=: Nodes.call takes the node's name as its own first argument
    r = await request.app["nodes"].call(s["node"], "sessions.command", timeout=30, pane=s["pane"], what=name, value=value)
    request.app["db"].event("you", "command", f"/{name} {value}", s["project"], data={"to": f"{s['node']}/{s.get('name')}"})
    return ok({"result": r})


HIDDEN = "hidden-sessions"  # past sessions put out of sight (node/id: when), for every device


def hidden(app: web.Application) -> dict:
    return json.loads(app["db"].get(HIDDEN) or "{}")


async def history(request: web.Request) -> web.Response:
    node = request.match_info["node"]
    found = await request.app["nodes"].call(node, "sessions.history", timeout=60)
    gone = hidden(request.app)
    for s in found:
        s["hidden"] = f"{node}/{s['id']}" in gone
    return ok({"sessions": found})


async def hide(request: web.Request) -> web.Response:
    """A past session out of the list (or back in it): its transcript stays where it is."""
    m = request.match_info
    key = f"{m['node']}/{m['sid']}"
    gone = hidden(request.app)
    if (await body(request)).get("hidden", True):
        gone[key] = time.time()
    else:
        gone.pop(key, None)
    request.app["db"].set(HIDDEN, json.dumps(gone))
    return ok({"hidden": key in gone})


async def end(request: web.Request) -> web.Response:
    """A live session ended: its herdr pane closed, Claude Code with it (its conversation stays, in the past ones)."""
    s = live_session(request)
    r = await request.app["nodes"].call(s["node"], "sessions.close", timeout=30, pane=s["pane"])
    request.app["db"].event("you", "session_end", s.get("title") or s.get("name") or s["id"], s["project"],
                            data={"to": f"{s['node']}/{s.get('name')}"})
    return ok({"result": r})


# files

async def fs_call(request: web.Request, method: str, timeout: float = 30, **extra) -> object:
    q = request.query
    return await request.app["nodes"].call(request.match_info["node"], method, timeout=timeout,
                                           root=q.get("root", ""), path=q.get("path", ""), **extra)


async def fs_roots(request: web.Request) -> web.Response:
    return ok({"roots": await request.app["nodes"].call(request.match_info["node"], "fs.roots")})


async def fs_list(request: web.Request) -> web.Response:
    return ok(await fs_call(request, "fs.list", hidden=request.query.get("hidden") == "1"))


async def fs_read(request: web.Request) -> web.Response:
    r = await fs_call(request, "fs.read", timeout=60)
    if r.get("kind") == "text" and r["name"].lower().endswith(MARKDOWN):
        r["html"] = markdown(r["text"], images=True)
    q = request.query
    r["results"] = results_for(request.app, request.match_info["node"], q.get("root", ""), q.get("path", ""))
    return ok(r)


def raw_headers(request: web.Request, r: dict) -> dict:
    mime = r.get("mime") or "application/octet-stream"
    disposition = "attachment" if request.query.get("download") else "inline"
    headers = {"Cache-Control": "private, max-age=60", "Content-Type": mime,
               "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(r['name'])}"}
    if mime != "application/pdf" and (not mime.startswith("image/") or mime == "image/svg+xml"):
        headers["Content-Security-Policy"] = SANDBOX  # a file never runs scripts as the site
    return headers


async def fs_raw(request: web.Request) -> web.StreamResponse:
    """A file as it is. From a node that reads parts of files, streamed part by part, whatever its size, and by
    range (a video's seeking, a big mesh): each part asked for by its path, through the node's checks. From an older
    node, whole, up to its limit."""
    snap = request.app["nodes"].snapshots.get(request.match_info["node"]) or {}
    if "fs.raw.range" not in (snap.get("features") or []):
        r = await fs_call(request, "fs.raw", timeout=120)
        return web.Response(body=base64.b64decode(r["data"]), headers=raw_headers(request, r))
    r = await fs_call(request, "fs.raw", timeout=60, offset=0, length=0)
    size, headers = r["size"], raw_headers(request, r) | {"Accept-Ranges": "bytes"}
    start, stop, status = 0, size, 200
    if request.headers.get("Range"):
        try:
            rng = request.http_range
        except ValueError:
            return web.Response(status=416, headers={"Content-Range": f"bytes */{size}"})
        if rng.start is not None:
            start = max(0, size + rng.start) if rng.start < 0 else rng.start
            stop = size if rng.start < 0 or rng.stop is None else min(rng.stop, size)
            if start >= stop:
                return web.Response(status=416, headers={"Content-Range": f"bytes */{size}"})
            status = 206
            headers["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
    resp = web.StreamResponse(status=status, headers=headers)
    resp.content_length = stop - start
    await resp.prepare(request)
    if request.method == "HEAD":
        return resp
    pos = start
    try:
        while pos < stop:
            part = await fs_call(request, "fs.raw", timeout=120, offset=pos, length=min(RAW_PART, stop - pos))
            data = base64.b64decode(part["data"])
            if not data:
                break  # the file shrank meanwhile
            await resp.write(data)
            pos += len(data)
    except ConnectionResetError:  # the browser stopped reading: a video seeking elsewhere, a page closed
        return resp
    await resp.write_eof()
    return resp


async def fetch_to(request: web.Request, dst: Path, size: int) -> None:
    """A node's file, whole, into dst: by parts from a node that reads parts, else in one piece (up to its limit)."""
    snap = request.app["nodes"].snapshots.get(request.match_info["node"]) or {}
    with open(dst, "wb") as f:
        if "fs.raw.range" not in (snap.get("features") or []):
            f.write(base64.b64decode((await fs_call(request, "fs.raw", timeout=120))["data"]))
            return
        pos = 0
        while pos < size:
            part = await fs_call(request, "fs.raw", timeout=120, offset=pos, length=min(RAW_PART, size - pos))
            data = base64.b64decode(part["data"])
            if not data:
                break  # the file shrank meanwhile
            f.write(data)
            pos += len(data)


async def fs_preview(request: web.Request) -> web.StreamResponse:
    """A presentation as PDF pages, for Files: made once on this computer (preview.py), then kept. With prepare=1,
    only made, and said so, for the page to show what it waits for (the first time takes PowerPoint some seconds)."""
    q, node = request.query, request.match_info["node"]
    if not q.get("path", "").lower().endswith(preview.PRESENTATION):
        raise ValueError("not a presentation")
    info = await fs_call(request, "fs.read", timeout=60)  # its size and time, through the node's checks
    if info["size"] > preview.MAX:
        raise ValueError(f"larger than {preview.MAX // 2**20} MB: download it")
    name = info.get("name") or q["path"].rsplit("/", 1)[-1]
    k = preview.key(node, q.get("root", ""), info.get("path") or q["path"], info["size"],
                    str(info.get("mtime_ns") or info.get("mtime")))
    pdf = preview.folder() / f"{k}.pdf"
    mark = pdf.with_suffix(".repaired")  # its pages came from a copy PowerPoint repaired: said with them
    if not pdf.is_file():
        async with preview.lock:
            if not pdf.is_file():  # made while this one waited
                if not preview.converter():
                    raise NodeError("no_converter", "the hub's computer has neither LibreOffice nor PowerPoint to "
                                                    "show it: download it", 501)
                src = preview.folder() / f"{k}{Path(name).suffix.lower()}"
                try:
                    await fetch_to(request, src, info["size"])
                    if await preview.convert(src, pdf):
                        mark.touch()
                except RuntimeError as e:
                    raise NodeError("not_shown", str(e), 422) from None
                finally:
                    src.unlink(missing_ok=True)
                preview.prune()
    os.utime(pdf)  # shown now: kept the longest
    if q.get("prepare"):
        return ok({"ready": True, "by": preview.converter(), "repaired": mark.is_file()})
    return web.FileResponse(pdf, headers={"Content-Type": "application/pdf", "Cache-Control": "private, max-age=3600",
                                          "Content-Disposition": f"inline; filename*=UTF-8''{quote(Path(name).stem)}.pdf"})


async def fs_write(request: web.Request) -> web.Response:
    d = await body(request)
    node = request.match_info["node"]
    r = await request.app["nodes"].call(node, "fs.write", timeout=60, root=str(d.get("root", "")),
                                        path=str(d.get("path", "")), text=str(d.get("text", "")), base=d.get("base"))
    request.app["db"].event("you", "file_save", f"{d.get('root')}/{d.get('path')}", data={"node": node})
    return ok(r)


async def fs_manage(request: web.Request) -> web.Response:
    """A new folder, a rename or a move, a delete (into that computer's trash for a month), a file sent from the
    site: done by the node, through the same checks as a save."""
    action = request.match_info["action"]
    d = await body(request)
    node = request.match_info["node"]
    root, path = str(d.get("root", "")), str(d.get("path", ""))
    extra = {"mkdir": {}, "move": {"to": str(d.get("to", ""))}, "delete": {},
             "upload": {"data": str(d.get("data", "")), "replace": bool(d.get("replace"))}}[action]
    r = await request.app["nodes"].call(node, f"fs.{action}", timeout=120, root=root, path=path, **extra)
    told = f"{root}/{path}" + (f" → {extra['to']}" if action == "move" else "")
    request.app["db"].event("you", f"file_{action}", told, data={"node": node})
    return ok(r)


# terminals

TERM_TYPED_MAX = 64 * 1024  # what a page sends at once (a paste), at most


async def terminal(request: web.Request) -> web.StreamResponse:
    """A terminal on a computer, for Files (a shell on the device sharing its files, opened in the
    folder shown): a WebSocket that opens a shell in a shared folder (?root=&path=&cols=&rows=), or attaches to one
    open already (?id=, since= what the page holds of it). Then what the shell prints goes to the page, from where the
    page is and never twice, and what is typed in the page goes to the shell."""
    app, node = request.app, request.match_info["node"]
    nodes = app["nodes"]
    # a GET, which the guard lets through without the X-Base header: only from base's own pages
    if request.headers.get("Origin") not in app["origins"]:
        return fail(403, "forbidden", "cross-site request")
    snap = nodes.snapshots.get(node) or {}
    if "terminal" not in (snap.get("features") or []):
        return fail(409, "unknown", f"{node} runs an older base, without the terminal")
    q = request.query
    tid = q.get("id") or secrets.token_hex(8)
    since = int(q["since"]) if q.get("since", "").isdigit() else None
    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=4 * TERM_TYPED_MAX)
    await ws.prepare(request)
    watch = nodes.watch(node, tid)  # before the node starts printing: nothing it prints is missed
    conn = nodes.conns.get(node)
    attached = False
    sender = None
    try:
        if q.get("id"):
            r = await nodes.call(node, "term.attach", id=tid, since=since)
        else:
            r = await nodes.call(node, "term.open", id=tid, root=q.get("root", ""), path=q.get("path", ""),
                                 cols=q.get("cols", 80), rows=q.get("rows", 24), watch=True)
            app["db"].event("you", "terminal", f"opened in {r.get('cwd')}", data={"node": node})
        attached = True
        await ws.send_json({"t": "hello", **{k: r.get(k) for k in ("id", "cwd", "root", "path", "shell", "started")}})
        have = int(r["to"])
        await ws.send_json({"t": "out", "text": r["text"], "to": have, "reset": bool(r["reset"])})
        if r.get("ended") is not None:
            await ws.send_json({"t": "end", "code": r.get("code")})
        sender = asyncio.create_task(term_forward(ws, watch, have))
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            try:
                d = json.loads(msg.data)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            if "in" in d:
                await nodes.notify(node, "term.input", id=tid, data=str(d["in"])[:TERM_TYPED_MAX])
            elif "size" in d and isinstance(d["size"], list) and len(d["size"]) == 2:
                await nodes.notify(node, "term.resize", id=tid, cols=d["size"][0], rows=d["size"][1])
    except NodeError as e:
        if not ws.closed:
            await ws.send_json({"t": "error", "code": e.code, "message": str(e)})
    except (ValueError, TypeError, KeyError) as e:  # an answer not as expected (an older node...)
        if not ws.closed:
            await ws.send_json({"t": "error", "code": "failed", "message": str(e)[:300]})
    finally:
        if sender is not None:
            sender.cancel()
        nodes.unwatch(node, tid, watch)
        # told only on the connection it attached through: a node that reconnected since forgot it already
        if attached and conn is not None and nodes.conns.get(node) is conn:
            await nodes.notify(node, "term.detach", id=tid)
        await ws.close()
    return ws


async def term_forward(ws: web.WebSocketResponse, watch, have: int) -> None:
    """What the node pushes for a terminal, to one page: from where the page is (what it got when it attached
    already, dropped), in order. A gap, a page too slow, or the node gone: the page attaches again."""
    try:
        while True:
            d = await watch.q.get()
            if watch.lagging or d.get("offline"):
                await ws.close(code=4000, message=b"attach again")
                return
            if "end" in d:
                await ws.send_json({"t": "end", "code": d["end"]})
                continue
            at, out = int(d.get("at", 0)), str(d.get("out", ""))
            if at + len(out) <= have:
                continue
            if at > have:
                await ws.close(code=4000, message=b"attach again")
                return
            out, have = out[have - at:], at + len(out)
            await ws.send_json({"t": "out", "text": out, "to": have})
    except (ConnectionError, RuntimeError):
        pass


async def terminal_close(request: web.Request) -> web.Response:
    node, tid = request.match_info["node"], request.match_info["tid"]
    r = await request.app["nodes"].call(node, "term.close", id=tid)
    request.app["db"].event("you", "terminal", "ended from base", data={"node": node})
    return ok(r)


# git

async def git_all(request: web.Request) -> web.Response:
    nodes = request.app["nodes"]
    return ok({"nodes": {name: {"online": nodes.online(name), "at": at, "repos": repos}
                         for name, (at, repos) in nodes.git.items() if nodes.sharing(name)}})


async def git_refresh(request: web.Request) -> web.Response:
    node = request.match_info["node"]
    repos = await request.app["nodes"].call(node, "git.repos", timeout=180)
    request.app["nodes"]._push(node, "git", repos)
    return ok({"repos": repos})


async def git_status(request: web.Request) -> web.Response:
    q = request.query
    return ok(await request.app["nodes"].call(request.match_info["node"], "git.status", root=q.get("root", ""),
                                              rel=q.get("path", "")))


async def git_log(request: web.Request) -> web.Response:
    q = request.query
    return ok(await fs_call(request, "git.log", skip=int(q.get("skip", 0)), limit=min(int(q.get("limit", 50)), 200)))


async def git_show(request: web.Request) -> web.Response:
    return ok(await fs_call(request, "git.show", timeout=90, commit=request.query.get("commit", "")))


async def git_diff(request: web.Request) -> web.Response:
    return ok(await fs_call(request, "git.diff", timeout=90))


# projects

async def real_paths(app: web.Application) -> None:
    """The projects' folders with their links resolved, per node (asked again every 10 minutes)."""
    cache = app["cache"].setdefault("real", {})
    for node in app["nodes"].conns:
        at, _ = cache.get(node, (0, {}))
        if time.time() - at < 600:
            continue
        home = (app["nodes"].snapshots.get(node) or {}).get("home")
        paths = sorted({proj.expand(p["paths"][node], home) for p in projects(app) if node in p["paths"]})
        try:
            cache[node] = (time.time(), await app["nodes"].call(node, "fs.real", timeout=20, paths=paths))
        except NodeError:
            pass


def project_view(app: web.Application, p: dict, live: list[dict]) -> dict:
    db, nodes = app["db"], app["nodes"]
    counts = {r["status"]: r["n"] for r in
              db.all("SELECT status, COUNT(*) AS n FROM tasks WHERE project = ? GROUP BY status", p["id"])}
    repos = []
    for node, path in p["paths"].items():
        if not nodes.sharing(node):
            continue
        snap = nodes.snapshots.get(node) or {}
        full = proj.expand(path, snap.get("home"))
        full = app["cache"].get("real", {}).get(node, (0, {}))[1].get(full) or full
        roots = {r["name"]: r["path"] for r in snap.get("roots") or []}
        for r in (nodes.git.get(node) or (0, []))[1]:
            base = roots.get(r["root"])
            if base and proj.same(full, base.rstrip("/\\") + "/" + r["path"]):
                repos.append(r | {"node": node})
    return p | {"counts": counts, "sessions": [s for s in live if s["project"] == p["id"]],
                "reports": db.reports(p["id"]), "repos": repos}


async def projects_list(request: web.Request) -> web.Response:
    app = request.app
    await real_paths(app)
    live = sessions(app)
    known = {p["id"] for p in projects(app)}
    out = [project_view(app, p, live) for p in projects(app)]
    others = sorted({s["project"] for s in live} | {r["project"] for r in app["db"].reports()} |
                    {r["project"] for r in app["db"].all("SELECT DISTINCT project FROM tasks")})
    for pid in others:
        if pid not in known:
            out.append(project_view(app, {"id": pid, "name": pid, "area": "unlisted", "about": "", "links": {},
                                          "paths": {}, "agents": [], "results": [], "papers": []}, live))
    return ok({"projects": out})


async def project_rename(request: web.Request) -> web.Response:
    pid = request.match_info["id"]
    name = str((await body(request)).get("name", ""))
    proj.rename(request.app["projects_file"], pid, name)
    request.app["db"].event("you", "project_rename", name, pid)
    return ok({"id": pid, "name": " ".join(name.split())})


async def project_assign(request: web.Request) -> web.Response:
    """A session given to a project (or to none: its folder decides again), by its name, in projects.toml."""
    d = await body(request)
    agent, pid = str(d.get("agent", "")), d.get("project") or None
    proj.assign(request.app["projects_file"], agent, pid)
    request.app["db"].event("you", "agent_assign", f"{agent} → {pid or 'its folder'}", pid)
    return ok({"agent": agent, "project": pid})


async def project_files(request: web.Request) -> web.Response:
    """The newest results (or papers) of a project, from every computer holding it that is online."""
    app = request.app
    kind = "papers" if request.query.get("kind") == "papers" else "results"
    p = next((x for x in projects(app) if x["id"] == request.match_info["id"]), None)
    if p is None:
        raise KeyError("project")
    key = f"{kind}:{p['id']}"
    cached = app["cache"].get(key)
    if cached and time.time() - cached[0] < 60 and not request.query.get("fresh"):
        return ok(cached[1])
    items, errors = [], {}
    for node, path in p["paths"].items():
        if not p[kind] or not app["nodes"].online(node):
            continue
        home = (app["nodes"].snapshots.get(node) or {}).get("home")
        try:
            found = await app["nodes"].call(node, "fs.latest", timeout=60, path=proj.expand(path, home),
                                            patterns=p[kind], limit=40 if kind == "papers" else 24)
            items.extend(f | {"node": node} for f in found)
        except NodeError as e:
            errors[node] = str(e)
    items.sort(key=lambda f: -f["mtime"])
    data = {"items": items, "errors": errors}
    app["cache"][key] = (time.time(), data)
    return ok(data)


# what agents report (MCP tools and `base report`), signed with their computer's node token

def locate(snap: dict, path: str) -> tuple[str, str] | None:
    best = None
    for r in snap.get("roots") or []:
        rel = proj.within(path, r["path"])
        if rel is not None and (best is None or len(r["path"]) > len(best[2])):
            best = (r["name"], rel, r["path"])
    return (best[0], best[1]) if best else None


async def agent_api(request: web.Request) -> web.Response:
    app, db = request.app, request.app["db"]
    node = request["node"]
    action = request.match_info["action"]
    d = await body(request)
    snap = app["nodes"].snapshots.get(node) or {}
    agent = str(d.get("agent") or "").strip()[:60]
    who = agent or f"agent@{node}"
    cwd = str(d.get("cwd") or "")
    link = f"{node}/{d['session']}" if d.get("session") else None  # the reporting session, kept with its comments
    project = str(d.get("project") or "").strip().lower()
    if not proj.ID.fullmatch(project):
        project = proj.project_of(projects(app), node, cwd, agent, snap.get("home")) or proj.guess_id(cwd)

    def task_of(key: str = "task") -> dict | None:
        if d.get(key) in (None, ""):
            return None
        t = db.task(int(d[key]))
        if t is None:
            raise KeyError(f"task #{d[key]}")
        return t

    if action == "status":
        summary = str(d.get("summary", "")).strip()
        if not summary:
            raise ValueError("summary is required")
        db.report(project, node, who, summary, str(d.get("doing") or ""), str(d.get("next") or ""),
                  str(d.get("blocked") or ""))
        db.event(who, "status", summary[:500], project, data={k: d.get(k) for k in ("doing", "next", "blocked") if d.get(k)})
        return ok({"ok": True, "project": project})
    if action == "task_add":
        tid = db.add_task(project, str(d.get("title", "")).strip() or "untitled", who, body=str(d.get("body") or ""),
                          status=d.get("status") or "todo", parent=d.get("parent"), node=node, agent=agent or None)
        return ok({"id": tid, "project": project})
    if action == "task_update":
        t = task_of("id")
        if t is None:
            raise ValueError("id is required")
        was = t["status"]
        t = db.update_task(t["id"], who, **{k: d.get(k) for k in ("status", "title", "body")})
        news = []
        if t["status"] != was:
            news.append(f"{who} moved it from {LABELS.get(was, was)} to {LABELS.get(t['status'], t['status'])}.")
        if d.get("note"):
            db.comment(f"task:{t['id']}", who, str(d["note"]), session=link)
            db.event(who, "note", str(d["note"])[:500], t["project"], t["id"])
            news.append(f"{who} noted: {d['note']}")
        if news:
            in_background(app, tell_linked(app, t, " ".join(news), link))
        return ok({"id": t["id"], "status": t["status"], "project": t["project"]})
    if action == "tasks":
        rows = db.tasks(None if d.get("all") else project, done_limit=10)
        links = db.links()
        return ok({"project": project, "tasks": [{k: t[k] for k in ("id", "project", "status", "title", "agent", "parent")}
                                                 | {"related": links.get(t["id"], [])} for t in rows]})
    if action == "task_get":
        t = task_of("id")
        if t is None:
            raise ValueError("id is required")
        cs = db.comments(f"task:{t['id']}")[-12:]
        return ok({k: t[k] for k in ("id", "project", "status", "title", "body", "agent", "parent")}
                  | {"related": related_view(db, t["id"]),
                     "comments": [{"by": c["actor"], "at": c["at"], "text": c["body"]} for c in cs]})
    if action == "ask":
        question = str(d.get("question", "")).strip()
        if not question:
            raise ValueError("question is required")
        options = [str(o) for o in d.get("options") or []]
        text = question + ("\n\nOptions:\n" + "\n".join(f"- {o}" for o in options) if options else "")
        t = task_of()
        if t is None:
            tid = db.add_task(project, question.split("\n", 1)[0][:140], who, body=text, status="input", node=node,
                              agent=agent or None)
        else:
            tid = t["id"]
            db.update_task(tid, who, status="input", agent=agent or None, node=node)
            db.comment(f"task:{tid}", who, text, session=link)
        db.event(who, "ask", question[:500], project, tid)
        return ok({"task": tid, "project": project,
                   "note": "The user sees this in their inbox. Their answer will be typed into this session: "
                           "end your turn now."})
    if action == "result":
        title = str(d.get("title", "")).strip()
        if not title:
            raise ValueError("title is required")
        path = str(d.get("path") or "")
        if path:
            path = proj.absolute(path, cwd)
        where = locate(snap, path) if path else None
        data = {"node": node, "path": path or None, "root": where[0] if where else None,
                "rel": where[1] if where else None, "url": d.get("url"), "note": d.get("note"),
                "session": d.get("session")}  # where the user's feedback on it goes
        t = task_of()
        eid = db.event(who, "result", title[:300], project, t["id"] if t else None, data)
        if t is not None:
            db.comment(f"task:{t['id']}", who, f"Result: {title}" + "".join(f"\n\n{x}" for x in (
                d.get("url"), f"`{path}`" if path else None, d.get("note")) if x), session=link)  # links to open it
            about = path or d.get("url")
            in_background(app, tell_linked(app, t, f"{who} posted a result: \"{title}\"" + (f" ({about})." if about else "."),
                                           link))
        return ok({"event": eid, "project": project, "shown": bool(where) or bool(d.get("url"))})
    if action == "note":
        text = str(d.get("text", "")).strip()
        if not text:
            raise ValueError("text is required")
        t = task_of()
        if t is not None:
            db.comment(f"task:{t['id']}", who, text, session=link)
        db.event(who, "note", text[:500], project, t["id"] if t else None)
        return ok({"project": project})
    raise KeyError(action)


async def node_ws(request: web.Request) -> web.StreamResponse:
    return await request.app["nodes"].serve(request, request["node"])


async def close_nodes(app: web.Application) -> None:
    """On shutdown, the nodes' connections closed at once (they reconnect), rather than waited for."""
    for conn in list(app["nodes"].conns.values()):
        await conn.ws.close(message=b"hub restarting")


# the app

def create_app(dev: bool = False) -> web.Application:
    cfg = load("hub.toml").get("hub") or {}
    db = DB(Path(cfg.get("db") or state_dir() / "hub.db").expanduser())
    app = web.Application(middlewares=[guard], client_max_size=16 * 1024 * 1024)
    listen = cfg.get("listen") or "127.0.0.1:8770"
    port = listen.rsplit(":", 1)[1]
    public = (cfg.get("public_url") or f"http://127.0.0.1:{port}").rstrip("/")  # none: this computer only
    app.update(dev=dev, db=db, nodes=Nodes(db), limiter=auth.Limiter(), cache={}, public=public, listen=listen,
               linked_told={}, background=set(),
               projects_file=config_dir() / "projects.toml",
               origins={public, f"http://127.0.0.1:{port}", f"http://localhost:{port}"},
               hosts={public.split("://", 1)[1], f"127.0.0.1:{port}", f"localhost:{port}"} | set(cfg.get("hosts") or []))
    # a terminal's WebSocket named too: 'self' covers ws: and wss: in today's browsers only (CSP 3)
    app["csp"] = CSP.replace("connect-src 'self'", "connect-src 'self' " + " ".join(
        sorted(o.replace("https://", "wss://").replace("http://", "ws://") for o in app["origins"])))
    backfill_inbox_log(app)
    r = app.router
    r.add_get("/", index)
    r.add_get("/static/{path:.*}", static)
    r.add_get("/api/health", health)
    r.add_post("/api/login", login)
    r.add_get("/api/login/status", login_status)
    r.add_post("/api/logout", logout)
    r.add_get("/api/devices", devices)
    r.add_post("/api/devices/{id}/revoke", revoke)
    r.add_post("/api/devices/{id}/allow", allow)
    r.add_get("/api/overview", overview)
    r.add_get("/api/nodes", nodes_list)
    r.add_post("/api/nodes", node_add)
    r.add_delete("/api/nodes/{name}", node_remove)
    r.add_post("/api/nodes/{name}/share", node_share)
    r.add_post("/api/seen", seen)
    r.add_get("/api/events", events)
    r.add_get("/api/inbox/history", inbox_history)
    r.add_get("/api/tasks", tasks_list)
    r.add_post("/api/tasks", task_add)
    r.add_get("/api/tasks/history", task_history)  # before {id}, which would take "history" for one
    r.add_get("/api/tasks/{id}", task_get)
    r.add_patch("/api/tasks/{id}", task_patch)
    r.add_delete("/api/tasks/{id}", task_delete)
    r.add_post("/api/tasks/{id}/comments", task_comment)
    r.add_post("/api/tasks/{id}/links", task_link)
    r.add_delete("/api/tasks/{id}/links/{other}", task_unlink)
    r.add_get("/api/results/{id}", result_get)
    r.add_post("/api/results/{id}/comments", result_comment)
    r.add_get("/api/agents/{node}/history", history)
    r.add_get("/api/agents/{node}/{sid}/transcript", transcript)
    r.add_get("/api/agents/{node}/{sid}/subagents", subagents)
    r.add_get("/api/agents/{node}/{sid}/step", step)
    r.add_post("/api/agents/{node}/image", agent_image)
    r.add_post("/api/agents/{node}/attach", agent_attach)
    r.add_post("/api/agents/{node}/{sid}/prompt", prompt)
    r.add_get("/api/agents/{node}/{sid}/screen", screen)
    r.add_post("/api/agents/{node}/{sid}/keys", keys)
    r.add_get("/api/agents/{node}/{sid}/mode", agent_mode)
    r.add_post("/api/agents/{node}/{sid}/mode", agent_mode)
    r.add_post("/api/agents/{node}/{sid}/command", agent_command)
    r.add_post("/api/agents/{node}/{sid}/end", end)
    r.add_post("/api/agents/{node}/{sid}/hide", hide)
    r.add_get("/api/files/{node}/roots", fs_roots)
    r.add_get("/api/files/{node}/list", fs_list)
    r.add_get("/api/files/{node}/read", fs_read)
    r.add_get("/api/files/{node}/raw", fs_raw)
    r.add_get("/api/files/{node}/preview", fs_preview)
    r.add_put("/api/files/{node}/write", fs_write)
    r.add_post("/api/files/{node}/{action:mkdir|move|delete|upload}", fs_manage)
    r.add_get("/api/terminals/{node}", terminal)
    r.add_post("/api/terminals/{node}/{tid}/close", terminal_close)
    r.add_get("/api/git", git_all)
    r.add_post("/api/git/{node}/refresh", git_refresh)
    r.add_get("/api/git/{node}/status", git_status)
    r.add_get("/api/git/{node}/log", git_log)
    r.add_get("/api/git/{node}/show", git_show)
    r.add_get("/api/git/{node}/diff", git_diff)
    r.add_get("/api/projects", projects_list)
    r.add_post("/api/projects/assign", project_assign)
    r.add_patch("/api/projects/{id}", project_rename)
    r.add_get("/api/projects/{id}/files", project_files)
    r.add_post("/api/agent/{action}", agent_api)
    r.add_get("/node", node_ws)
    app.on_response_prepare.append(security_headers)
    app.on_shutdown.append(close_nodes)
    return app


def main(dev: bool = False) -> None:
    logging.basicConfig(level="INFO", format="%(asctime)s %(name)s %(levelname)s %(message)s")
    app = create_app(dev)
    host, port = app["listen"].rsplit(":", 1)
    if host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("listening on %s: base is meant to listen on 127.0.0.1 only, behind cloudflared", host)
    if dev:
        log.warning("dev mode: no login needed from this computer itself (still needed through Cloudflare)")
    if not app["db"].get("key"):
        log.warning("no personal key yet: run `base key new`")
    log.info("base %s on http://%s:%s", __version__, host, port)
    web.run_app(app, host=host, port=int(port), print=None, access_log=None)
