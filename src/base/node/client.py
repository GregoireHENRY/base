"""A computer's node: a connection kept open to the hub, through which the hub asks what it needs (sessions,
transcripts, files, git) and the node tells, every few seconds, where its agents stand.

The node only connects out (to ws://127.0.0.1 on the hub's computer, wss://base.example.com/node elsewhere): nothing
listens on the computer for it. It authenticates with its own token, given by `base node add <name>` on the hub."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import unicodedata
from collections import OrderedDict
from pathlib import Path

import aiohttp

from .. import __version__, report, statusline
from ..config import single, state_dir
from . import sessions
from .files import Files, FsError
from .plan import Plan
from .gitrepo import Repos
from .terminal import Terminals
from .transcript import Index, subagents

log = logging.getLogger("base.node")
MSG_MAX = 96 * 1024 * 1024
SNAPSHOT_EVERY = 5
GIT_EVERY = 120
INDEXES = 8
# what this node can do beyond the first version, for the hub to ask only what it can (an older node lacks them)
FEATURES = ["fs.raw.range", "sessions.step", "sessions.image", "sessions.mode", "sessions.command", "statusline",
            "share", "sessions.close", "sessions.switched",  # switched: /model, /effort read from the transcript
            "terminal",  # a shell opened from Files, where node.toml turns it on
            "sessions.attach"]  # any file with a message (a PDF...), not only an image
LOCK_WAIT = 5  # seconds between two looks, for a second node, at whether the first has stopped
# Termux on an Android phone: base shows it the switch between sharing its files and being a viewer only, and its
# wake lock follows (sharing, the phone stays awake for the hub; a viewer only, it sleeps as it likes)
ANDROID = hasattr(sys, "getandroidapilevel") or "com.termux" in os.environ.get("PREFIX", "")


def file_name(name: str) -> str:
    """A node's name as a part of a file's name in the state folder (its lock, its heartbeat)."""
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)
IMAGE_MAX = 10 * 1024 * 1024
IMAGE_DAYS = 30  # how long images sent with replies are kept
IMAGE_KINDS = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF87a", "gif"), (b"GIF89a", "gif"))


def image_kind(data: bytes) -> str | None:
    """png, jpg, gif or webp, from the file's first bytes (never from what the browser says)."""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return next((ext for magic, ext in IMAGE_KINDS if data.startswith(magic)), None)


# a file sent with a message (a PDF, a deck, a table), in pieces: a request to the hub is at most 16 MB
ATTACH_MAX = 64 * 1024 * 1024
ATTACH_DIR = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")  # each file's own folder, which keeps its name free
WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}


def attach_name(name: str) -> str:
    """A file's name as kept for a session: its last part, its letters without their accents, and the rest of what a
    path in a message could break on made _ (a space ends Claude Code's @path): "Présentation finale.pdf" is
    Presentation_finale.pdf. Its extension kept, 120 characters at most; never empty, nor a name Windows keeps for a
    device. Given its own result, it gives it back: the pieces after the first name the file by it."""
    name = re.split(r"[\\/]", name or "")[-1]
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._")
    ext = re.sub(r"[^A-Za-z0-9_-]+", "_", ext).strip("_")[:12]
    if not stem or stem.split(".")[0].upper() in WINDOWS_DEVICES:
        stem = f"file_{stem}" if stem else "file"
    stem = stem[: 119 - len(ext) if ext else 120].rstrip("._") or "file"
    return f"{stem}.{ext}" if ext else stem


class Node:
    def __init__(self, cfg: dict):
        n = cfg.get("node") or {}
        if not n.get("name") or not n.get("hub"):
            raise SystemExit("base: node.toml needs [node] name and hub")
        self.cfg = cfg
        self.name = n["name"]
        self.hub = n["hub"]
        f = cfg.get("files") or {}
        self.files = Files(cfg.get("roots") or {"projects": "~/projects"}, deny=f.get("deny", ()),
                           writable=f.get("writable", True), history=state_dir() / "history", trash=state_dir() / "trash",
                           private=f.get("private", ()), allow=f.get("allow", ()), secrets=f.get("secrets", False))
        sessions.configure((cfg.get("claude") or {}).get("dir"))
        self.repos = Repos(self.files)
        self.terms = Terminals(cfg, self.files)
        self.plan = Plan()  # the plan's limits (weekly, Fable, 5-hour), asked of Anthropic every few minutes
        self.indexes: OrderedDict[str, Index] = OrderedDict()
        self.indexes_lock = threading.Lock()
        self.send_lock = asyncio.Lock()
        self.sharing = True  # until the hub says otherwise, as soon as it connects (see share)
        # touched while the hub hears from this node, for a start script to replace a node that went silent (in Termux,
        # the app swiped away left the node not answering, and opening Termux again left it as it was)
        self.alive = state_dir() / f"node-{file_name(self.name)}.alive"
        self.methods = {
            "ping": lambda: {"node": self.name, "time": time.time(), "version": __version__},
            "node.share": self.share,
            "sessions.live": sessions.live,
            "sessions.history": sessions.history,
            "sessions.transcript": self.transcript,
            "sessions.subagents": self.subagents,
            "sessions.step": self.step,
            "sessions.image": self.image,
            "sessions.attach": self.attach,
            "sessions.mode": sessions.mode,
            "sessions.command": sessions.command,
            "sessions.prompt": sessions.prompt,
            "sessions.screen": sessions.screen,
            "sessions.keys": sessions.keys,
            "sessions.close": sessions.close,
            "fs.roots": self.files.info,
            "fs.list": self.files.list,
            "fs.read": self.files.read,
            "fs.raw": self.files.raw,
            "fs.write": self.files.write,
            "fs.mkdir": self.files.mkdir,
            "fs.move": self.files.move,
            "fs.delete": self.files.delete,
            "fs.upload": self.files.upload,
            "fs.latest": self.latest,
            "fs.real": self.real,
            "git.repos": self.repos.all,
            "git.status": self.repos.status,
            "git.log": self.repos.log,
            "git.show": self.repos.show,
            "git.diff": self.repos.diff,
            "term.open": self.terms.open,
            "term.attach": self.terms.attach,
            "term.close": self.terms.close,
            "term.list": self.terms.list,
        }
        # what the hub only tells, with no answer, handled at once and in order (the keys typed in a terminal)
        self.notes = {"term.input": self.terms.input, "term.resize": self.terms.resize, "term.detach": self.terms.detach}

    # what the hub asks

    def share(self, on: bool) -> dict:
        """Whether this computer shares its files and git, as the hub keeps it (the switch the phone shows in base):
        not shared, this node refuses them too, and on a phone lets go of Termux's wake lock."""
        self.sharing = bool(on)
        if ANDROID:
            try:
                subprocess.run(["termux-wake-lock" if self.sharing else "termux-wake-unlock"], capture_output=True,
                               timeout=20)
            except (OSError, subprocess.SubprocessError) as e:
                log.warning("Termux's wake lock: %s", e)
        log.info("sharing its files: %s", "yes" if self.sharing else "no (a viewer only)")
        return {"sharing": self.sharing}

    def index(self, path: Path, side: bool = False) -> Index:
        key = str(path)
        with self.indexes_lock:
            idx = self.indexes.pop(key, None) or Index(path, side=side)
            self.indexes[key] = idx
            while len(self.indexes) > INDEXES:
                self.indexes.popitem(last=False)
        return idx

    def transcript(self, session: str, mode: str = "results", before: int | None = None, limit: int = 20,
                   sub: str | None = None) -> dict:
        if sub:
            path, side = sessions.subagent_path(session, sub), True
        else:
            path, side = sessions.transcript_path(session), False
            if path is None:
                raise FsError("not_found", "no transcript for this session")
        return self.index(path, side).view(mode=mode, before=before, limit=limit)

    def subagents(self, session: str) -> list[dict]:
        path = sessions.transcript_path(session)
        return subagents(path) if path else []

    def step(self, session: str, id: str, sub: str | None = None) -> dict:  # noqa: A002 - the hub's parameter name
        """One step of a transcript in full: the tool's input and what it gave back."""
        if sub:
            path, side = sessions.subagent_path(session, sub), True
        else:
            path, side = sessions.transcript_path(session), False
        if path is None:
            raise FsError("not_found", "no transcript for this session")
        try:
            return self.index(path, side).step(id)
        except KeyError:
            raise FsError("not_found", "no such step in this transcript") from None

    def image(self, data: str) -> dict:
        """An image you pasted or picked in a reply, saved where this computer's sessions can open it (by its path,
        in the message you send). Kept a month."""
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError:
            raise FsError("bad_request", "not base64") from None
        if len(raw) > IMAGE_MAX:
            raise FsError("too_big", f"larger than {IMAGE_MAX // 2**20} MB")
        ext = image_kind(raw)
        if ext is None:
            raise FsError("bad_request", "not a PNG, JPEG, GIF or WebP image")
        folder = state_dir() / "images"
        folder.mkdir(parents=True, exist_ok=True)
        cut = time.time() - IMAGE_DAYS * 86400
        for old in folder.iterdir():
            try:
                if old.is_file() and old.stat().st_mtime < cut:
                    old.unlink()
            except OSError:
                pass
        p = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}.{ext}"
        p.write_bytes(raw)
        return {"path": str(p)}

    def attach(self, filename: str, data: str, offset: int = 0, last: bool = True, part: str = "") -> dict:
        """A file the user picked, pasted or dropped into a message (a PDF, not only images), saved where
        this computer's sessions open it: the message names it by its path. Under its own name, which tells the agent
        what it is, in a folder of its own. It comes in pieces, a request to the hub being at most 16 MB: the first
        (offset 0) gives the part to name in the next ones, the last the path. Kept a month, as images are.
        filename, not name: the hub's call(name, method, **params) takes name for the computer's."""
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError:
            raise FsError("bad_request", "not base64") from None
        folder = state_dir() / "attachments"
        if offset == 0:
            cut = time.time() - IMAGE_DAYS * 86400
            for old in folder.iterdir() if folder.is_dir() else ():
                try:
                    if old.is_dir() and old.stat().st_mtime < cut:
                        shutil.rmtree(old, ignore_errors=True)
                except OSError:
                    pass
            part = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}/{attach_name(filename)}"
            (folder / part).parent.mkdir(parents=True)
        else:
            sub, _, fname = part.partition("/")
            if not ATTACH_DIR.fullmatch(sub) or attach_name(fname) != fname or not (folder / sub).is_dir():
                raise FsError("bad_request", "no such file on its way")
        p = folder / part
        tmp = p.with_name(p.name + ".part")
        have = tmp.stat().st_size if tmp.exists() else 0
        if offset != have:
            raise FsError("bad_request", "a piece of the file went missing: send it again")
        if have + len(raw) > ATTACH_MAX:
            shutil.rmtree(p.parent, ignore_errors=True)
            raise FsError("too_big", f"larger than {ATTACH_MAX // 2**20} MB")
        with tmp.open("ab") as f:
            f.write(raw)
        if not last:
            return {"part": part}
        tmp.replace(p)
        return {"path": str(p)}

    def latest(self, path: str, patterns: list[str], limit: int = 24) -> list[dict]:
        """The newest files matching patterns under an absolute path (which must lie in a shared folder)."""
        where = self.files.locate(path)
        if where is None:
            raise FsError("forbidden", f"{path} is not in a shared folder")
        return self.files.latest(where[0], where[1], patterns, limit)

    def real(self, paths: list[str]) -> dict:
        """Each path with its links resolved (a project's folder may be a link), or None outside the shared folders."""
        out = {}
        for p in paths[:200]:
            where = self.files.locate(p)
            out[p] = str(self.files.roots[where[0]] / where[1]) if where else None
        return out

    def snapshot(self) -> dict:
        sl = statusline.latest()  # what Claude Code's status line last said: each session's context, the limits
        live = sessions.live()
        for s in live:
            x = sl["sessions"].get(s["id"])
            if x:
                s |= {k: v for k, v in x.items() if v is not None and k != "at"}
        return {"node": self.name, "home": str(Path.home()), "host": socket.gethostname(), "os": platform.system(),
                "version": __version__, "features": FEATURES, "herdr": sessions.herdr_bin() is not None,
                "limits": sl["limits"], "limits_at": sl["limits_at"], "plan": self.plan.windows, "plan_at": self.plan.at,
                "roots": self.files.info() if self.sharing else [], "sharing": self.sharing, "android": ANDROID,
                "terminal": self.terms.enabled and self.sharing, "terminals": self.terms.list() if self.sharing else [],
                "sessions": live}

    # the connection

    async def send(self, ws, data: dict) -> None:
        async with self.send_lock:
            await ws.send_str(json.dumps(data, default=str))

    async def answer(self, ws, req: dict) -> None:
        rid, method, params = req.get("id"), req.get("method"), req.get("params") or {}
        fn = self.methods.get(method)
        try:
            if fn is None:
                raise FsError("unknown", f"unknown method {method}")
            if not self.sharing and method.startswith(("fs.", "git.", "term.")):  # the hub refuses them first
                raise FsError("not_sharing", f"{self.name} is not sharing its files now")
            reply = {"id": rid, "result": await asyncio.to_thread(fn, **params)}
        except FsError as e:
            reply = {"id": rid, "error": {"code": e.code, "message": str(e)}}
        except TypeError as e:
            reply = {"id": rid, "error": {"code": "bad_request", "message": str(e)}}
        except Exception as e:  # noqa: BLE001 - reported to the hub, the node carries on
            log.exception("%s failed", method)
            reply = {"id": rid, "error": {"code": "failed", "message": str(e)[:300]}}
        await self.send(ws, reply)

    def note(self, req: dict) -> None:
        fn = self.notes.get(req.get("method"))
        if fn is None or not self.sharing:
            return
        try:
            fn(**(req.get("params") or {}))
        except Exception as e:  # noqa: BLE001 - nothing to answer: logged, the node carries on
            log.warning("%s failed: %s", req.get("method"), e)

    async def push(self, ws) -> None:
        last, last_sent, last_git = None, 0.0, 0.0
        while True:
            snap = await asyncio.to_thread(self.snapshot)
            key = hashlib.sha1(json.dumps(snap, sort_keys=True, default=str).encode()).hexdigest()
            if key != last or time.time() - last_sent > 60:
                await self.send(ws, {"push": "snapshot", "data": snap})
                last, last_sent = key, time.time()
            try:
                self.alive.touch()
            except OSError:
                pass
            if not self.sharing:
                last_git = 0.0  # none while it is a viewer only; at once when it shares again
            elif time.time() - last_git > GIT_EVERY:
                repos = await asyncio.to_thread(self.repos.all)
                await self.send(ws, {"push": "git", "data": repos})
                last_git = time.time()
            if report.outbox().exists():
                await asyncio.to_thread(report.flush, self.cfg)
            await asyncio.to_thread(self.plan.refresh)  # asks only every few minutes
            await asyncio.to_thread(self.terms.sweep)  # ending a shell may wait for it a moment
            await asyncio.sleep(SNAPSHOT_EVERY)

    async def connect(self) -> None:
        h = report.headers(self.cfg)
        h.pop("Content-Type", None)
        h["X-Base-Node"] = self.name
        async with aiohttp.ClientSession() as http:
            async with http.ws_connect(self.hub, headers=h, heartbeat=30, max_msg_size=MSG_MAX) as ws:
                log.info("connected to %s as %s", self.hub, self.name)
                pusher = asyncio.create_task(self.push(ws))
                tasks: set[asyncio.Task] = set()
                loop = asyncio.get_running_loop()

                def sink(data: dict) -> None:  # a terminal's output, from its reader thread: sent before it reads on
                    asyncio.run_coroutine_threadsafe(self.send(ws, {"push": "term", "data": data}), loop).result(60)

                self.terms.sink = sink
                try:
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            req = json.loads(msg.data)
                            if "id" not in req:
                                self.note(req)
                                continue
                            t = asyncio.create_task(self.answer(ws, req))
                            tasks.add(t)
                            t.add_done_callback(tasks.discard)
                        elif msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED):
                            break
                finally:
                    self.terms.sink = None
                    self.terms.unwatch_all()  # each page attaches again once the hub is back
                    pusher.cancel()

    async def run(self) -> None:
        delay = 1
        while True:
            started = time.time()
            try:
                await self.connect()
            except aiohttp.WSServerHandshakeError as e:
                log.warning("the hub refused the node (%s %s): check node.toml's token", e.status, e.message)
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
                log.warning("hub unreachable: %s", e)
            if time.time() - started > 60:
                delay = 1
            log.info("reconnecting in %s s", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)


def main(cfg: dict) -> None:
    logging.basicConfig(level=os.environ.get("BASE_LOG", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    # One node per name on a computer: a second one (a second loop, a boot script, a login item, one started by hand)
    # waits here for the first to stop. Two connected take the connection from each other every few seconds: on a
    # phone an update left the old node running beside the new one, and they did for ten minutes, until
    # Android stopped both.
    name = str((cfg.get("node") or {}).get("name") or "node")
    path = state_dir() / f"node-{file_name(name)}.lock"
    held = single(path)  # kept for as long as this node runs
    if held is None:
        log.warning("another node named %s runs on this computer: this one waits for it to stop", name)
        while held is None:
            time.sleep(LOCK_WAIT)
            held = single(path)
        log.info("the other node stopped: this one starts")
    asyncio.run(Node(cfg).run())
