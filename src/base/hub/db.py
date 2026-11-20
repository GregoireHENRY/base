"""The hub's SQLite database.

settings   the digest of the personal key, and other single values
devices    each device where the key was typed: its session (as a digest), name, when last seen, whether revoked
nodes      each computer allowed to connect (its token as a digest) and its last snapshot and git state, so the site
           still shows them while the computer is off
tasks      every project's tasks, whoever wrote them (the user or an agent), with their status
reports    each agent's latest word on its project: a summary, what it is doing, what comes next, what blocks it
comments   on a task, a result, a file...
events     what happened, in order: tasks moved, questions asked and answered, results, prompts sent, files saved,
           logins; the activity log and the audit trail at once
seen       what the user already looked at, so the inbox stops showing it"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

STATUSES = ("input", "doing", "blocked", "todo", "review", "done")
LABELS = {"input": "Needs you", "doing": "In progress", "blocked": "Blocked", "todo": "To do", "review": "To review",
          "done": "Done"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY, sid TEXT UNIQUE NOT NULL, name TEXT NOT NULL, agent TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '', created REAL NOT NULL, seen REAL NOT NULL, revoked REAL, approved REAL, code TEXT);
CREATE TABLE IF NOT EXISTS nodes (
    name TEXT PRIMARY KEY, token TEXT NOT NULL, created REAL NOT NULL, seen REAL,
    snapshot TEXT, git TEXT, git_at REAL);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY, project TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL, parent INTEGER REFERENCES tasks(id) ON DELETE CASCADE, node TEXT, agent TEXT,
    origin TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, rank REAL NOT NULL);
CREATE INDEX IF NOT EXISTS tasks_project ON tasks(project, status);
CREATE TABLE IF NOT EXISTS reports (
    project TEXT NOT NULL, node TEXT NOT NULL, agent TEXT NOT NULL, at REAL NOT NULL, summary TEXT NOT NULL,
    doing TEXT NOT NULL DEFAULT '', next TEXT NOT NULL DEFAULT '', blocked TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (project, node, agent));
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT NOT NULL, target TEXT NOT NULL, body TEXT NOT NULL,
    sent TEXT);
CREATE INDEX IF NOT EXISTS comments_target ON comments(target);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT NOT NULL, kind TEXT NOT NULL, project TEXT, task INTEGER,
    body TEXT NOT NULL DEFAULT '', data TEXT);
CREATE INDEX IF NOT EXISTS events_project ON events(project, at);
CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS task_links (
    a INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE, b INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    at REAL NOT NULL, PRIMARY KEY (a, b));
CREATE TABLE IF NOT EXISTS inbox_log (key TEXT PRIMARY KEY, kind TEXT NOT NULL, at REAL NOT NULL, item TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS inbox_log_at ON inbox_log(at);
"""


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.c = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.c.row_factory = sqlite3.Row
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.execute("PRAGMA foreign_keys=ON")
        self.c.executescript(SCHEMA)
        # an agent's answer to the user's comment, kept as a comment of its own that says which one it answers
        cols = {r[1] for r in self.c.execute("PRAGMA table_info(comments)")}
        if "reply_to" not in cols:
            self.c.execute("ALTER TABLE comments ADD COLUMN reply_to INTEGER")
        # the session ("node/session id") a comment was written in or typed into: a click on it opens that moment
        # of the agent's chat
        if "session" not in cols:
            self.c.execute("ALTER TABLE comments ADD COLUMN session TEXT")
        # a new device waits for an OK, with a code shown on both screens; those logged in before came
        # in under the old rule, the key alone
        cols = {r[1] for r in self.c.execute("PRAGMA table_info(devices)")}
        if "approved" not in cols:
            self.c.execute("ALTER TABLE devices ADD COLUMN approved REAL")
            self.c.execute("UPDATE devices SET approved = created")
        if "code" not in cols:
            self.c.execute("ALTER TABLE devices ADD COLUMN code TEXT")
        self._logged: set[str] = set()  # inbox items already kept, this run: the overview asks every few seconds
        try:
            path.chmod(0o600)
        except OSError:
            pass

    def all(self, sql: str, *args) -> list[dict]:
        return [dict(r) for r in self.c.execute(sql, args)]

    def one(self, sql: str, *args) -> dict | None:
        r = self.c.execute(sql, args).fetchone()
        return dict(r) if r else None

    def run(self, sql: str, *args) -> int:
        return self.c.execute(sql, args).lastrowid

    def get(self, k: str, default: str | None = None) -> str | None:
        r = self.one("SELECT v FROM settings WHERE k = ?", k)
        return r["v"] if r else default

    def set(self, k: str, v: str) -> None:
        self.run("INSERT INTO settings (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", k, v)

    # events

    def event(self, actor: str, kind: str, body: str = "", project: str | None = None, task: int | None = None,
              data: dict | None = None) -> int:
        return self.run("INSERT INTO events (at, actor, kind, project, task, body, data) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        time.time(), actor, kind, project, task, body, json.dumps(data) if data else None)

    def events(self, project: str | None = None, task: int | None = None, limit: int = 100,
               kinds: tuple[str, ...] | None = None, since: float | None = None) -> list[dict]:
        sql, args = "SELECT * FROM events WHERE 1=1", []
        if project:
            sql += " AND project = ?"
            args.append(project)
        if task is not None:
            sql += " AND task = ?"
            args.append(task)
        if kinds:
            sql += f" AND kind IN ({','.join('?' * len(kinds))})"
            args.extend(kinds)
        if since:
            sql += " AND at >= ?"
            args.append(since)
        sql += " ORDER BY at DESC, id DESC LIMIT ?"
        args.append(limit)
        out = self.all(sql, *args)
        for e in out:
            e["data"] = json.loads(e["data"]) if e["data"] else None
        return out

    # tasks

    def task(self, tid: int) -> dict | None:
        return self.one("SELECT * FROM tasks WHERE id = ?", tid)

    def tasks(self, project: str | None = None, done_limit: int = 40) -> list[dict]:
        """Every open task, and the latest done ones, of a project or of all."""
        where, args = ("WHERE project = ?", [project]) if project else ("", [])
        open_ = self.all(f"SELECT * FROM tasks {where} {'AND' if where else 'WHERE'} status != 'done' "
                         "ORDER BY rank, id", *args)
        done = self.all(f"SELECT * FROM tasks {where} {'AND' if where else 'WHERE'} status = 'done' "
                        "ORDER BY updated DESC LIMIT ?", *args, done_limit)
        return open_ + done

    def add_task(self, project: str, title: str, actor: str, body: str = "", status: str = "todo",
                 parent: int | None = None, node: str | None = None, agent: str | None = None) -> int:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        if parent is not None and self.task(parent) is None:
            raise ValueError(f"no task #{parent}")
        now = time.time()
        tid = self.run("INSERT INTO tasks (project, title, body, status, parent, node, agent, origin, created, updated, rank) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       project, title.strip(), body.strip(), status, parent, node, agent, actor, now, now, now)
        self.event(actor, "task_add", title.strip(), project, tid, {"status": status})
        return tid

    def update_task(self, tid: int, actor: str, **fields) -> dict:
        t = self.task(tid)
        if t is None:
            raise KeyError(tid)
        changes = {k: v for k, v in fields.items()
                   if k in ("title", "body", "status", "project", "agent", "node", "parent", "rank") and v is not None
                   and v != t[k]}
        if "status" in changes and changes["status"] not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        if changes:
            changes["updated"] = time.time()
            self.run(f"UPDATE tasks SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?", *changes.values(), tid)
            if "status" in changes:
                self.event(actor, "task_status", t["title"], t["project"], tid,
                           {"from": t["status"], "to": changes["status"]})
            other = [k for k in changes if k not in ("status", "updated", "rank")]
            if other:
                self.event(actor, "task_edit", t["title"], t["project"], tid, {"fields": other})
        return self.task(tid)

    # tasks linked as related, each pair once, the smaller id first

    def link_tasks(self, a: int, b: int) -> bool:
        a, b = sorted((int(a), int(b)))
        if a == b:
            raise ValueError("a task is not linked to itself")
        return self.c.execute("INSERT OR IGNORE INTO task_links (a, b, at) VALUES (?, ?, ?)", (a, b, time.time())).rowcount > 0

    def unlink_tasks(self, a: int, b: int) -> bool:
        a, b = sorted((int(a), int(b)))
        return self.c.execute("DELETE FROM task_links WHERE a = ? AND b = ?", (a, b)).rowcount > 0

    def related(self, tid: int) -> list[int]:
        return [r["id"] for r in self.all("SELECT b AS id FROM task_links WHERE a = ? UNION SELECT a FROM task_links WHERE b = ? "
                                          "ORDER BY id", tid, tid)]

    def links(self) -> dict[int, list[int]]:
        out: dict[int, list[int]] = {}
        for r in self.all("SELECT a, b FROM task_links ORDER BY a, b"):
            out.setdefault(r["a"], []).append(r["b"])
            out.setdefault(r["b"], []).append(r["a"])
        return out

    # comments

    def comments(self, target: str) -> list[dict]:
        return self.all("SELECT * FROM comments WHERE target = ? ORDER BY at", target)

    def comment(self, target: str, actor: str, body: str, sent: str | None = None, reply_to: int | None = None,
                at: float | None = None, session: str | None = None) -> int:
        return self.run("INSERT INTO comments (at, actor, target, body, sent, reply_to, session) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        at or time.time(), actor, target, body.strip(), sent, reply_to, session)

    # reports

    def report(self, project: str, node: str, agent: str, summary: str, doing: str = "", next_: str = "",
               blocked: str = "") -> None:
        self.run("INSERT INTO reports (project, node, agent, at, summary, doing, next, blocked) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                 "ON CONFLICT(project, node, agent) DO UPDATE SET at = excluded.at, summary = excluded.summary, "
                 "doing = excluded.doing, next = excluded.next, blocked = excluded.blocked",
                 project, node, agent, time.time(), summary, doing, next_, blocked)

    def reports(self, project: str | None = None) -> list[dict]:
        if project:
            return self.all("SELECT * FROM reports WHERE project = ? ORDER BY at DESC", project)
        return self.all("SELECT * FROM reports ORDER BY at DESC")

    # seen

    def seen(self, keys: list[str]) -> set[str]:
        if not keys:
            return set()
        rows = self.all(f"SELECT key FROM seen WHERE key IN ({','.join('?' * len(keys))})", *keys)
        return {r["key"] for r in rows}

    def mark_seen(self, key: str) -> None:
        self.run("INSERT OR REPLACE INTO seen (key, at) VALUES (?, ?)", key, time.time())

    def seen_at(self, keys: list[str]) -> dict[str, float]:
        if not keys:
            return {}
        rows = self.all(f"SELECT key, at FROM seen WHERE key IN ({','.join('?' * len(keys))})", *keys)
        return {r["key"]: r["at"] for r in rows}

    # the inbox's history: each item it showed, kept as it was then, by its log key (in case one is dismissed too
    # fast, or by mistake)

    def log_inbox(self, items: list[dict]) -> None:
        for i in items:
            if i["log"] not in self._logged:
                self.run("INSERT OR IGNORE INTO inbox_log (key, kind, at, item) VALUES (?, ?, ?, ?)",
                         i["log"], i["kind"], i.get("at") or time.time(), json.dumps(i))
                self._logged.add(i["log"])

    def inbox_log(self, before: float | None = None, limit: int = 50) -> list[dict]:
        rows = self.all("SELECT * FROM inbox_log WHERE at < ? ORDER BY at DESC, key DESC LIMIT ?",
                        1e18 if before is None else before, limit)
        return [json.loads(r["item"]) | {"log": r["key"], "at": r["at"]} for r in rows]

    # the board's history: every task, its comments counted, the latest one with it, newest activity first

    def task_history(self, project: str | None = None) -> list[dict]:
        where, args = ("WHERE t.project = ?", [project]) if project else ("", [])
        rows = self.all("SELECT t.*, (SELECT COUNT(*) FROM comments c WHERE c.target = 'task:' || t.id) AS ncomments, "
                        "(SELECT id FROM comments c WHERE c.target = 'task:' || t.id ORDER BY at DESC, id DESC LIMIT 1) "
                        f"AS latest FROM tasks t {where}", *args)
        ids = [r["latest"] for r in rows if r["latest"]]
        latest = {c["id"]: c for c in self.all(
            f"SELECT id, at, actor, body FROM comments WHERE id IN ({','.join('?' * len(ids))})", *ids)} if ids else {}
        for r in rows:
            c = latest.get(r.pop("latest"))
            r["latest"] = c
            r["last"] = max(r["updated"], c["at"] if c else 0)
        return rows
