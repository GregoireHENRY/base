"""What agents tell base: where their project stands, its tasks, their questions for the user, their results.

Used by the MCP server (`base mcp`: the tools Claude Code agents call) and by `base report ...` on the command line.
Each report says which session sent it (found from the Claude Code process it runs under), is signed with this
computer's node token, and goes to the hub. When the hub cannot be reached, it waits in an outbox
(<state>/outbox.jsonl) and is sent, in order, before the next report or by the node."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: Claude Code may run there and start `base mcp` natively
    fcntl = None
    import msvcrt

from .config import load, state_dir

CLAUDE = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
QUEUED = {"status", "task_add", "task_update", "ask", "result", "note"}  # what may wait for the hub; reads cannot


class ReportError(Exception):
    pass


def node_config() -> dict:
    return load("node.toml", required=True)


def hub_url(cfg: dict) -> str:
    """http(s)://host of the hub, from the node's ws(s)://host/node."""
    url = cfg["node"]["hub"]
    return re.sub(r"^ws", "http", url).rsplit("/node", 1)[0]


def headers(cfg: dict) -> dict:
    token = cfg["node"].get("token") or os.environ.get("BASE_NODE_TOKEN", "")
    # a name of its own: Cloudflare refuses Python's (Python-urllib/3.x) with error 1010 before the hub sees anything
    # (a report through the public address got "base refused: Forbidden")
    h = {"Authorization": f"Bearer {token}", "Content-Type": "application/json", "X-Base": "1", "User-Agent": "base"}
    access = cfg.get("access") or {}
    if access.get("client_id"):
        h["CF-Access-Client-Id"] = access["client_id"]
        h["CF-Access-Client-Secret"] = access.get("client_secret", "")
    return h


def _parent(pid: int) -> int:
    if os.name == "nt":
        cmd = ["powershell.exe", "-NoProfile", "-Command",
               f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').ParentProcessId"]
    else:
        cmd = ["ps", "-o", "ppid=", "-p", str(pid)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
        return int(out.strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


@contextlib.contextmanager
def _locked(path: Path):
    """One writer at a time on the outbox (several agents may report at once)."""
    with open(path, "w") as lock:
        if fcntl is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield
            return
        # Windows: a lock on the file's first byte (LK_LOCK tries again every second, for 10 s)
        msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


_me: dict | None = None


def whoami() -> dict:
    """The Claude Code session this process runs under: its registry entry, found by walking up the parents."""
    global _me
    if _me is None or _me.get("session") is None:
        _me = _whoami()
    return _me


def _whoami() -> dict:
    pid = os.getppid()
    for _ in range(8):
        f = CLAUDE / "sessions" / f"{pid}.json"
        if f.exists():
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                return {"session": d.get("sessionId"), "agent": d.get("name") or "", "cwd": d.get("cwd") or os.getcwd()}
            except (OSError, ValueError):
                break
        pid = _parent(pid)
        if pid <= 1:
            break
    return {"session": None, "agent": os.environ.get("BASE_AGENT", ""), "cwd": os.getcwd()}


def _post(cfg: dict, action: str, body: dict) -> dict:
    req = urllib.request.Request(f"{hub_url(cfg)}/api/agent/{action}", data=json.dumps(body).encode(),
                                 headers=headers(cfg), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error", {})
            msg = msg.get("message") if isinstance(msg, dict) else msg
        except (ValueError, AttributeError):
            msg = e.reason
        raise ReportError(f"base refused: {msg}") from None


def outbox() -> Path:
    return state_dir() / "outbox.jsonl"


def flush(cfg: dict) -> int:
    """Send the reports waiting in the outbox, oldest first; returns how many are still waiting."""
    box = outbox()
    if not box.exists():
        return 0
    with _locked(box.with_suffix(".lock")):
        lines = [l for l in box.read_text(encoding="utf-8").splitlines() if l.strip()]
        left = []
        for i, line in enumerate(lines):
            try:
                body = json.loads(line)
            except ValueError:
                continue
            try:
                _post(cfg, body["action"], body)
            except ReportError:
                continue  # refused for good: dropped
            except (urllib.error.URLError, OSError):
                left = lines[i:]
                break
        tmp = box.with_suffix(".tmp")
        tmp.write_text("".join(l + "\n" for l in left), encoding="utf-8")
        os.replace(tmp, box)
        return len(left)


def send(action: str, **payload) -> dict:
    cfg = node_config()
    body = {"action": action, "node": cfg["node"]["name"], "sent": time.time(), **whoami(),
            **{k: v for k, v in payload.items() if v is not None}}
    try:
        flush(cfg)
        return _post(cfg, action, body)
    except (urllib.error.URLError, OSError):
        if action not in QUEUED:
            raise ReportError("base is unreachable") from None
        box = outbox()
        box.parent.mkdir(parents=True, exist_ok=True)
        with _locked(box.with_suffix(".lock")):
            with open(box, "a", encoding="utf-8") as f:
                f.write(json.dumps(body) + "\n")
        return {"queued": True, "note": "base is unreachable right now: this report will be sent automatically later"}
