"""The nodes connected to the hub: one WebSocket each, carrying the hub's questions and the node's answers and
snapshots. A node's last snapshot and git state are also kept in the database, so the site still shows them, marked
as old, while the computer is off."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import time

from aiohttp import WSMsgType, web

from .db import DB

log = logging.getLogger("base.hub")
MSG_MAX = 96 * 1024 * 1024
WATCH_MAX = 2000  # a terminal's messages waiting for a page that reads them too slowly: then it attaches again


class NodeError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.status = code, status


class Conn:
    def __init__(self, name: str, ws: web.WebSocketResponse):
        self.name, self.ws = name, ws
        self.pending: dict[int, asyncio.Future] = {}
        self.ids = itertools.count(1)
        self.since = time.time()
        self.lock = asyncio.Lock()

    async def notify(self, method: str, params: dict) -> None:
        """Told, with no answer awaited (the keys typed in a terminal): sent in the order told."""
        async with self.lock:
            await self.ws.send_str(json.dumps({"method": method, "params": params}))

    async def call(self, method: str, params: dict, timeout: float) -> object:
        rid = next(self.ids)
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        try:
            async with self.lock:
                await self.ws.send_str(json.dumps({"id": rid, "method": method, "params": params}))
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise NodeError("timeout", f"{self.name} did not answer in time", 504) from None
        finally:
            self.pending.pop(rid, None)


class Watch:
    """A page attached to a terminal: what its node pushes for that terminal, in the order it comes."""

    def __init__(self):
        self.q: asyncio.Queue = asyncio.Queue(maxsize=WATCH_MAX)
        self.lagging = False

    def put(self, data: dict) -> None:
        try:
            self.q.put_nowait(data)
        except asyncio.QueueFull:
            self.lagging = True


class Nodes:
    def __init__(self, db: DB):
        self.db = db
        self.conns: dict[str, Conn] = {}
        self.watching: dict[tuple[str, str], set[Watch]] = {}  # (node, terminal) -> the pages attached to it
        self.snapshots: dict[str, dict] = {}
        self.git: dict[str, tuple[float, list]] = {}
        self.changed = asyncio.Event()
        self.tasks: set[asyncio.Task] = set()
        for row in db.all("SELECT name, seen, snapshot, git, git_at FROM nodes"):
            if row["snapshot"]:
                self.snapshots[row["name"]] = json.loads(row["snapshot"]) | {"seen": row["seen"]}
            if row["git"]:
                self.git[row["name"]] = (row["git_at"] or 0, json.loads(row["git"]))

    def names(self) -> list[str]:
        return [r["name"] for r in self.db.all("SELECT name FROM nodes ORDER BY name")]

    def online(self, name: str) -> bool:
        return name in self.conns

    def sharing(self, name: str) -> bool:
        """Whether a computer shares its files and git now: the switch the phone shows in base (the
        phone a viewer only, or sharing too). On unless turned off; kept here, so it holds while the computer is off."""
        return self.db.get(f"share:{name}") != "0"

    def state(self) -> list[dict]:
        out = []
        for row in self.db.all("SELECT name, seen FROM nodes ORDER BY name"):
            snap = self.snapshots.get(row["name"]) or {}
            shared = self.sharing(row["name"])
            out.append({"name": row["name"], "online": self.online(row["name"]), "seen": row["seen"],
                        "host": snap.get("host"), "os": snap.get("os"), "herdr": snap.get("herdr"),
                        "roots": snap.get("roots") or [] if shared else [], "home": snap.get("home"),
                        "version": snap.get("version"), "sharing": shared, "android": bool(snap.get("android")),
                        "switch": "share" in (snap.get("features") or []), "features": snap.get("features") or [],
                        "terminal": bool(snap.get("terminal")) and shared,
                        "terminals": snap.get("terminals") or [] if shared else []})
        return out

    async def call(self, name: str, method: str, timeout: float = 30, **params) -> object:
        if method.startswith(("fs.", "git.", "term.")) and not self.sharing(name):
            raise NodeError("not_sharing", f"{name} is not sharing its files now", 403)
        conn = self.conns.get(name)
        if conn is None:
            raise NodeError("offline", f"{name} is offline", 503)
        reply = await conn.call(method, params, timeout)
        return reply

    async def notify(self, name: str, method: str, **params) -> bool:
        """Told to a node with no answer awaited; False when it is not connected (or no longer)."""
        conn = self.conns.get(name)
        if conn is None:
            return False
        try:
            await conn.notify(method, params)
        except (ConnectionError, RuntimeError) as e:  # closing meanwhile
            log.info("node %s not told %s: %s", name, method, e)
            return False
        return True

    def watch(self, name: str, tid: str) -> Watch:
        w = Watch()
        self.watching.setdefault((name, tid), set()).add(w)
        return w

    def unwatch(self, name: str, tid: str, w: Watch) -> None:
        ws = self.watching.get((name, tid))
        if ws is not None:
            ws.discard(w)
            if not ws:
                del self.watching[(name, tid)]

    async def share(self, name: str, on: bool) -> None:
        """The switch turned: kept, and told to the computer's node when it is connected (it refuses its files too,
        and a phone then lets go of its wake lock: it sleeps as it likes). Told again at each connection."""
        self.db.set(f"share:{name}", "1" if on else "0")
        self.changed.set()
        await self._tell_share(name)

    async def _tell_share(self, name: str) -> None:
        conn = self.conns.get(name)
        if conn is None:
            return
        try:
            await conn.call("node.share", {"on": self.sharing(name)}, 20)
        except NodeError as e:  # a node from before the switch: it shares, as it always did
            log.info("node %s not told whether it shares: %s", name, e)

    async def serve(self, request: web.Request, name: str) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=MSG_MAX)
        await ws.prepare(request)
        old = self.conns.get(name)
        if old is not None:
            await old.ws.close(message=b"replaced by a new connection")
        conn = self.conns[name] = Conn(name, ws)
        self._seen(name)
        log.info("node %s connected from %s", name, request.headers.get("CF-Connecting-IP") or request.remote)
        self.changed.set()
        # whether it shares, as it starts each time sharing: a task, since its answer comes through the loop below
        told = asyncio.create_task(self._tell_share(name))
        self.tasks.add(told)
        told.add_done_callback(self.tasks.discard)
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    continue
                if "push" in data:
                    self._push(name, data["push"], data.get("data"))
                elif data.get("id") in conn.pending:
                    fut = conn.pending[data["id"]]
                    if fut.done():
                        continue
                    if "error" in data:
                        e = data["error"] or {}
                        status = {"not_found": 404, "forbidden": 403, "conflict": 409, "read_only": 403,
                                  "too_big": 413, "agent_blocked": 409, "not_sharing": 403, "terminal_off": 403,
                                  "too_many": 409}.get(e.get("code"), 400)
                        fut.set_exception(NodeError(e.get("code", "failed"), e.get("message", "failed"), status))
                    else:
                        fut.set_result(data.get("result"))
        finally:
            if self.conns.get(name) is conn:
                del self.conns[name]
                self._seen(name)
                log.info("node %s disconnected", name)
                self.changed.set()
            for fut in conn.pending.values():
                if not fut.done():
                    fut.set_exception(NodeError("offline", f"{name} disconnected", 503))
            # its terminals' pages attach again, through the connection that replaced this one or once the node is
            # back: the node forgot who watched what when this one ended
            for (n, _), watches in list(self.watching.items()):
                if n == name:
                    for w in watches:
                        w.put({"offline": True})
        return ws

    def _seen(self, name: str) -> None:
        self.db.run("UPDATE nodes SET seen = ? WHERE name = ?", time.time(), name)

    def _push(self, name: str, kind: str, data) -> None:
        now = time.time()
        if kind == "snapshot" and isinstance(data, dict):
            self.snapshots[name] = data | {"seen": now}
            self.db.run("UPDATE nodes SET seen = ?, snapshot = ? WHERE name = ?", now, json.dumps(data), name)
            self.changed.set()
        elif kind == "term" and isinstance(data, dict):
            for w in list(self.watching.get((name, str(data.get("id"))), ())):
                w.put(data)
        elif kind == "git" and isinstance(data, list):
            self.git[name] = (now, data)
            self.db.run("UPDATE nodes SET git = ?, git_at = ? WHERE name = ?", json.dumps(data), now, name)
