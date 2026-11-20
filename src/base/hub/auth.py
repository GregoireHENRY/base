"""Who may use the hub.

The user, with the personal key: typed once per device (never in a link), after which the device holds a random session
in an HttpOnly, SameSite=Strict cookie for a year, revocable from the site or with `base devices`. A new device gets
in only once the user allows it from a device already in: until then its session opens nothing, and it shows a code
to match on the device allowing
it; or `base devices --allow` on the hub's computer, when no device is left. Each computer's node, with its own
token. Only SHA-256 digests of the key, the sessions and the tokens are stored. Wrong keys are limited per address
(5 per 15 minutes) and overall (30 per hour)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque

from aiohttp import web

from .db import DB

COOKIE = "base_session"
YEAR = 365 * 86400
LOCAL = ("127.0.0.1", "::1")
WAITING = 1800  # how long a new device waits for an OK
WAITING_MAX = 5  # devices waiting at once, at most
CODE = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0 and O, 1 and I: read on one screen, compared on another


def digest(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def new_key() -> str:
    return "base-" + secrets.token_urlsafe(32)


def new_token() -> str:
    return "node-" + secrets.token_urlsafe(32)


def via_cloudflare(request: web.Request) -> bool:
    return bool(request.headers.get("CF-Ray") or request.headers.get("CF-Connecting-IP"))


def client_ip(request: web.Request) -> str:
    ip = request.remote or ""
    if ip in LOCAL and request.headers.get("CF-Connecting-IP"):  # through cloudflared on this computer
        return request.headers["CF-Connecting-IP"]
    return ip


class Limiter:
    def __init__(self, per_ip: int = 5, ip_window: float = 900, total: int = 30, total_window: float = 3600):
        self.per_ip, self.ip_window, self.total, self.total_window = per_ip, ip_window, total, total_window
        self.ips: dict[str, deque] = defaultdict(deque)
        self.all: deque = deque()

    def _trim(self, q: deque, window: float) -> None:
        cut = time.time() - window
        while q and q[0] < cut:
            q.popleft()

    def blocked(self, ip: str) -> bool:
        self._trim(self.ips[ip], self.ip_window)
        self._trim(self.all, self.total_window)
        return len(self.ips[ip]) >= self.per_ip or len(self.all) >= self.total

    def fail(self, ip: str) -> None:
        now = time.time()
        self.ips[ip].append(now)
        self.all.append(now)


def check_key(db: DB, key: str) -> bool:
    stored = db.get("key")
    return bool(stored and key) and hmac.compare_digest(digest(key), stored)


def open_session(db: DB, name: str, agent: str, ip: str, waiting: bool = False) -> str:
    """A device's session: in at once, or (waiting) once the user allows it, its code shown on both screens."""
    sid = secrets.token_urlsafe(32)
    now = time.time()
    code = "".join(secrets.choice(CODE) for _ in range(4)) if waiting else None
    db.run("INSERT INTO devices (sid, name, agent, ip, created, seen, approved, code) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
           digest(sid), name[:80] or "device", agent[:300], ip, now, now, None if waiting else now, code)
    return sid


def expire_waiting(db: DB) -> None:
    """Devices that waited too long: refused."""
    db.run("UPDATE devices SET revoked = ? WHERE approved IS NULL AND revoked IS NULL AND created <= ?",
           time.time(), time.time() - WAITING)


def waiting(db: DB, request: web.Request) -> dict | None:
    """The device this browser is, while it waits for an OK."""
    sid = request.cookies.get(COOKIE)
    if not sid:
        return None
    return db.one("SELECT id, name, code, created FROM devices WHERE sid = ? AND approved IS NULL AND revoked IS NULL "
                  "AND created > ?", digest(sid), time.time() - WAITING)


def device(db: DB, request: web.Request) -> dict | None:
    """The device this browser is, once allowed (and not logged out)."""
    sid = request.cookies.get(COOKIE)
    if not sid:
        return None
    d = db.one("SELECT id, name, seen FROM devices WHERE sid = ? AND revoked IS NULL AND approved IS NOT NULL",
               digest(sid))
    if d and time.time() - d["seen"] > 60:
        db.run("UPDATE devices SET seen = ?, ip = ? WHERE id = ?", time.time(), client_ip(request), d["id"])
    return d


def node_of(db: DB, request: web.Request) -> str | None:
    """The node a request comes from, by its bearer token."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    d = digest(auth[7:].strip())
    for row in db.all("SELECT name, token FROM nodes"):
        if hmac.compare_digest(row["token"], d):
            return row["name"]
    return None
