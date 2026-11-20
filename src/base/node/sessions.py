"""The Claude Code sessions of this computer.

Live ones come from Claude Code's own registry (~/.claude/sessions/<pid>.json: name, folder, busy or idle) merged with
herdr's view of the panes (working, blocked on a question or an approval, done, idle), when herdr is installed. Past
ones come from the transcripts (~/.claude/projects/<folder>/<session>.jsonl). Replies go through herdr, which types
them into the session as if at the keyboard; it refuses a session waiting at a question or an approval dialog."""

from __future__ import annotations

import glob
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import time
from pathlib import Path

from .files import FsError
from .transcript import clean, clip, content_text, origin_kind, questions

log = logging.getLogger("base.node")
CLAUDE = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
WSL = "microsoft" in platform.uname().release.lower() or bool(os.environ.get("WSL_DISTRO_NAME"))
DRIVE = re.compile(r"([A-Za-z]):[\\/](.*)")
SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
AGENT_ID = re.compile(r"[0-9a-zA-Z_-]{1,64}")
PANE = re.compile(r"w[0-9A-Za-z]+:p[0-9A-Za-z]+")  # w1:p2; herdr on Windows numbers workspaces with letters (wC:p1)
KEY = re.compile(r"[A-Za-z0-9+-]{1,16}")
TAIL = 512 * 1024

# herdr's lifecycle states, and the registry's when herdr does not know the session
STATUS = {"blocked": "input", "working": "working", "done": "done", "idle": "idle",
          "busy": "working", "shell": "shell"}


class HerdrError(FsError):
    def __init__(self, code: str, message: str):
        super().__init__(code, message)


def configure(claude_dir: str | None = None) -> Path:
    """Where Claude Code keeps its sessions: as configured, else ~/.claude, else, in WSL with Claude Code running on
    Windows, the Windows user's .claude (/mnt/c/Users/<name>/.claude)."""
    global CLAUDE
    if claude_dir:
        CLAUDE = Path(claude_dir).expanduser()
    elif WSL and not (CLAUDE / "sessions").is_dir():
        found = [Path(p).parent for p in glob.glob("/mnt/[a-z]/Users/*/.claude/sessions")]
        if len(found) == 1:
            CLAUDE = found[0]
        elif found:
            log.warning("several Windows .claude folders (%s): set [claude] dir in node.toml", ", ".join(map(str, found)))
    log.info("Claude Code sessions from %s", CLAUDE)
    return CLAUDE


def windows() -> bool:
    """Claude Code runs on Windows and this node in WSL: its PIDs and paths are Windows ones."""
    return WSL and str(CLAUDE).startswith("/mnt/")


def local_path(path: str) -> str:
    """A Windows path as WSL sees it (C:\\Users\\x -> /mnt/c/Users/x); others unchanged."""
    m = DRIVE.fullmatch(path or "")
    if m and windows():
        return f"/mnt/{m.group(1).lower()}/" + m.group(2).replace("\\", "/")
    return path


def same_dir(a: str, b: str) -> bool:
    """Whether two folders are the same one; on Windows whatever their case and slashes (Claude Code may say c:\\x
    where herdr says C:\\x)."""
    if not a or not b:
        return False
    if os.name == "nt":
        return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))
    return a == b


_win_pids: tuple[float, set[int] | None] = (0.0, None)


def windows_pids() -> set[int] | None:
    """The running Windows processes, from tasklist.exe (on Windows, or from WSL, which runs Windows programs);
    None when it cannot tell."""
    global _win_pids
    if time.time() - _win_pids[0] < 4:
        return _win_pids[1]
    try:
        out = subprocess.run(["tasklist.exe", "/FO", "CSV", "/NH"], capture_output=True, timeout=10).stdout
        pids = set()
        for line in out.decode("utf-8", "replace").splitlines():
            cols = line.split('","')
            if len(cols) > 1 and cols[1].isdigit():
                pids.add(int(cols[1]))
    except (OSError, subprocess.SubprocessError):
        pids = None
    _win_pids = (time.time(), pids)
    return pids


def pid_alive(pid) -> bool:
    if os.name == "nt":  # on Windows, os.kill(pid, 0) would send the process a Ctrl+C
        pids = windows_pids()
        return pids is None or int(pid) in pids
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (TypeError, ValueError, OSError):
        return False


def registry() -> list[dict]:
    out = []
    win = windows_pids() if windows() else None
    for p in (CLAUDE / "sessions").glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or not SESSION_ID.fullmatch(str(d.get("sessionId", ""))):
            continue
        if windows():
            if win is not None and d.get("pid") not in win:
                continue
            if win is None and time.time() - (d.get("updatedAt") or 0) / 1000 > 6 * 3600:
                continue
        elif not pid_alive(d.get("pid", 0)):
            continue
        bridge = str(d.get("bridgeSessionId") or "")
        out.append({"id": d["sessionId"], "pid": d.get("pid"), "name": d.get("name") or "",
                    "cwd": local_path(d.get("cwd") or ""), "state": d.get("status") or "", "kind": d.get("kind") or "",
                    "remote": f"https://claude.ai/code/{bridge}" if bridge.startswith("session_") else None,
                    "started": (d.get("startedAt") or 0) / 1000, "version": d.get("version") or ""})
    return out


def herdr_bin() -> str | None:
    found = shutil.which("herdr")
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "herdr"
    return str(local) if local.exists() else None


def herdr(*args: str, timeout: float = 15, as_json: bool = True):
    b = herdr_bin()
    if not b:
        raise HerdrError("no_herdr", "herdr is not installed on this computer")
    try:
        r = subprocess.run([b, *args], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise HerdrError("timeout", "herdr did not answer") from None
    out = r.stdout.decode("utf-8", "replace")
    if r.returncode != 0:
        msg = (r.stderr.decode("utf-8", "replace") or out).strip()
        code = next((c for c in ("agent_blocked", "agent_prompt_stalled") if c in msg), "herdr")
        raise HerdrError(code, msg[:400] or "herdr failed")
    if not as_json:
        return out
    try:
        return json.loads(out)
    except ValueError:
        return {"output": out.strip()}


def herdr_agents() -> list[dict] | None:
    try:
        return (herdr("agent", "list", timeout=8).get("result") or {}).get("agents") or []
    except (FsError, ValueError):
        return None


_paths: dict[str, Path] = {}


def transcript_path(session: str) -> Path | None:
    if not SESSION_ID.fullmatch(session or ""):
        raise FsError("bad_request", "not a session id")
    p = _paths.get(session)
    if p is not None and p.exists():
        return p
    hits = list((CLAUDE / "projects").glob(f"*/{session}.jsonl"))
    if not hits:
        return None
    p = max(hits, key=lambda h: h.stat().st_mtime)
    _paths[session] = p
    return p


def subagent_path(session: str, agent: str) -> Path:
    p = transcript_path(session)
    if p is None or not AGENT_ID.fullmatch(agent or ""):
        raise FsError("not_found", "no such subagent")
    f = p.with_suffix("") / "subagents" / f"agent-{agent}.jsonl"
    if not f.exists():
        raise FsError("not_found", "no such subagent")
    return f


_tails: dict[str, tuple[int, float, dict]] = {}

# what /model and /effort print in the transcript (Claude Code 2.1.282 to 2.1.329): "Set model to `Opus 5.5` and saved as
# your default for new sessions" (or "... with `max` effort", "... · `max` effort for this session only"), "Kept model
# as `Opus 5.5`", "Set effort level to max (this session only): ..."
SET_MODEL = re.compile(r"<local-command-stdout>(?:Set model to|Kept model as) `([^`]+)`([^<]*)")
SET_EFFORT = re.compile(r"<local-command-stdout>Set effort level to (\w+)")
WITH_EFFORT = re.compile(r"`(\w+)` effort")


def switched(d: dict) -> dict:
    """A /model or /effort run in the session, from what it printed: {"model": "Opus 5.5", "effort": "max" or None},
    {"effort": "max"}, else {}. Written as a user message (or, in some versions, a local_command system entry)."""
    c = d.get("content") if d.get("type") == "system" else (d.get("message") or {}).get("content")
    if not isinstance(c, str) or not c.startswith("<local-command-stdout>"):
        return {}
    m = SET_MODEL.match(c)
    if m:
        e = WITH_EFFORT.search(m.group(2))
        return {"model": m.group(1), "effort": e.group(1) if e else None}
    m = SET_EFFORT.match(c)
    return {"effort": m.group(1)} if m else {}


def tail(path: Path) -> dict:
    """From the end of a transcript: when it last moved, the agent's last text, your last prompt, its title."""
    try:
        st = path.stat()
    except OSError:
        return {}
    cached = _tails.get(str(path))
    if cached and cached[0] == st.st_size and cached[1] == st.st_mtime:
        return cached[2]
    with open(path, "rb") as f:
        f.seek(max(0, st.st_size - TAIL))
        lines = f.read().split(b"\n")
    if st.st_size > TAIL:
        lines = lines[1:]
    info = {"last_at": "", "said": "", "asked": "", "title": "", "mtime": st.st_mtime, "size": st.st_size}
    named = made = ""  # the title given with /rename, the one Claude Code makes up: the Claude app shows the first
    for raw in reversed(lines):
        if not raw.strip():
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        typ = d.get("type")
        if not info["last_at"] and d.get("timestamp"):
            info["last_at"] = d["timestamp"]
        if typ == "custom-title" and not named:
            named = d.get("customTitle") or ""
        elif typ == "ai-title" and not made:
            made = d.get("aiTitle") or ""
        if d.get("isSidechain"):
            continue
        # the latest permission mode (on user messages)
        if typ == "user" and "mode" not in info and d.get("permissionMode"):
            info["mode"] = d["permissionMode"]
        # what it is on, when no status line says better (a computer may run none): the newest of what /model and
        # /effort printed there and of what its replies were made with. Its last reply alone kept saying Fable after
        # the session was moved to Opus from base, until it answered once. A switch of model makes an effort said
        # before it the other model's (Claude Code keeps one per model): not known then, unless the switch says it.
        if typ in ("user", "system") and not d.get("isMeta"):
            sw = switched(d)
            if "model" in sw:
                if "model" not in info:
                    info["model"] = sw["model"]
                    info.setdefault("effort", sw["effort"])
            elif sw:
                info.setdefault("effort", sw["effort"])
        if typ == "assistant" and "model" not in info:
            m = (d.get("message") or {}).get("model")
            if m and m != "<synthetic>":  # an error shown as a reply (a limit hit) was made by no model
                info["model"] = m
                info.setdefault("effort", d.get("effort"))
        if typ == "assistant" and not info["said"]:
            for b in reversed((d.get("message") or {}).get("content") or []):
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and (b.get("text") or "").strip():
                    info["said"] = clip(b["text"], 300)
                    break
                # what it told you between steps: thinking shown as "updates" (transcript.py says more)
                if b.get("type") == "thinking" and d.get("thinkingDisplay") == "updates" and (b.get("thinking") or "").strip():
                    info["said"] = clip(b["thinking"], 300)
                    break
                if b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion":
                    info["said"] = "Asks: " + clip(questions(b.get("input")), 290)
                    break
        elif typ == "user" and not info["asked"] and not d.get("isMeta"):
            text, _, results = content_text((d.get("message") or {}).get("content"))
            text = clean(text)
            if not results and origin_kind(d) in (None, "human") and text and not text.startswith("<"):
                info["asked"] = clip(text, 200)
        if info["said"] and info["asked"] and info["last_at"] and named and "model" in info:
            break
    info["title"] = named or made
    _tails[str(path)] = (st.st_size, st.st_mtime, info)
    return info


def pair(sessions: list[dict], panes: list[dict]) -> dict[int, dict]:
    """Each session's herdr pane, by the session's index. A reply is typed into that pane as at its keyboard, so a
    wrong pair hands your words to another agent: a pair is made only when it is the one possible both ways (this
    pane for this session, this session for this pane), first by title and folder, then by title, then by folder.
    Otherwise the session has no pane (no reply box) rather than a guessed one.

    A pane's terminal title is its session's title, the one the Claude app shows, not the registry's name (often
    derived: main-01): two sessions in one folder are told apart by it. Titles repeat, though (a resumed session keeps
    its title), and a session may run outside herdr (the Claude app, an IDE) in a folder where another runs in it."""

    def titled(s: dict, a: dict) -> bool:
        return (a.get("terminal_title_stripped") or "") in {t for t in (s.get("title"), s.get("name")) if t}

    def here(s: dict, a: dict) -> bool:
        return any(same_dir(s.get("cwd") or "", local_path(a.get(k) or "")) for k in ("cwd", "foreground_cwd"))

    out: dict[int, dict] = {}
    left, free = list(range(len(sessions))), list(panes)
    for rule in (lambda s, a: titled(s, a) and here(s, a), titled, here):
        found = True
        while found:  # a pair made can leave another one the only one possible
            found = False
            for i in list(left):
                mine = [a for a in free if rule(sessions[i], a)]
                if len(mine) == 1 and [j for j in left if rule(sessions[j], mine[0])] == [i]:
                    out[i] = mine[0]
                    left.remove(i)
                    free.remove(mine[0])
                    found = True
    return out


def live() -> list[dict]:
    """Every live session, with herdr's state and pane when herdr knows it, and the end of its transcript."""
    sessions = registry()
    agents = herdr_agents()
    for s in sessions:
        path = transcript_path(s["id"])
        s["transcript"] = path is not None
        if path is not None:
            s |= tail(path)
    free = [a for a in agents or [] if a.get("agent") == "claude"]
    panes = pair(sessions, free)
    out = []
    for i, s in enumerate(sessions):
        a = panes.get(i)
        if a is not None:
            free.remove(a)
        s["pane"] = a.get("pane_id") if a else None
        s["herdr"] = a.get("agent_status") if a else None
        s["status"] = STATUS.get(s["herdr"] or "", None) or STATUS.get(s["state"], s["state"] or "unknown")
        out.append(s)
    for a in free + [x for x in agents or [] if x.get("agent") != "claude"]:
        out.append({"id": f"pane-{a.get('pane_id', '').replace(':', '-')}", "name": a.get("terminal_title_stripped") or a.get("agent"),
                    "cwd": a.get("foreground_cwd") or a.get("cwd") or "", "pane": a.get("pane_id"), "agent": a.get("agent"),
                    "herdr": a.get("agent_status"), "status": STATUS.get(a.get("agent_status") or "", "unknown"),
                    "transcript": False})
    return out


def history(days: float = 45, limit: int = 300) -> list[dict]:
    """Transcripts of the last days, newest first, with their title and last texts."""
    cut = time.time() - days * 86400
    files = []
    for p in (CLAUDE / "projects").glob("*/*.jsonl"):
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if m >= cut and SESSION_ID.fullmatch(p.stem):
            files.append((m, p))
    files.sort(reverse=True)
    out = []
    for m, p in files[:limit]:
        info = tail(p)
        out.append({"id": p.stem, "folder": p.parent.name, "mtime": m, "size": info.get("size"),
                    "title": info.get("title", ""), "said": info.get("said", ""), "asked": info.get("asked", ""),
                    "last_at": info.get("last_at", "")})
    return out


def prompt(pane: str, text: str) -> dict:
    """A message typed into a session, and sent. herdr writes the text then Enter, which alone does not prove a turn
    started (a message with two image paths sat in the session's input box, folded into "[Pasted text #1 +3
    lines]", its Enter lost, while base showed it as sent). With --wait, herdr says agent_prompt_stalled when nothing
    starts within 5 s; then, if the message still sits in the input box, one Enter. Never the text again: herdr warns
    that a stalled prompt may still have arrived. Says whether it started, for the page to say so."""
    if not PANE.fullmatch(pane or ""):
        raise FsError("bad_request", "not a herdr pane")
    text = (text or "").strip()
    if not text or len(text) > 20000:
        raise FsError("bad_request", "empty or too long")
    started = ("--until", "working", "--until", "blocked")  # as soon as it works, or asks: not when it is done
    try:
        return herdr("agent", "prompt", pane, text, "--wait", *started, "--timeout", "12000", timeout=20)
    except HerdrError as e:
        # a herdr without --wait refuses it before typing anything ("unknown option: --wait", as 0.9.5 words an
        # unknown flag; clap's "unexpected argument"): as before
        if "unknown option" in str(e) or "unexpected argument" in str(e):
            return herdr("agent", "prompt", pane, text, timeout=20)
        if e.code != "agent_prompt_stalled":
            raise
    if not waiting(screen(pane, 12), text):
        return {"stalled": True, "pressed": False, "started": False}
    keys(pane, ["enter"])
    try:
        herdr("agent", "wait", pane, *started, "--timeout", "5000", timeout=10)
    except HerdrError:
        return {"stalled": True, "pressed": True, "started": False}
    return {"stalled": True, "pressed": True, "started": True}


def waiting(text: str, message: str) -> bool:
    """Whether a message sits unsent in Claude Code's input box, the last ❯ line of its screen: as typed, or folded
    into "[Pasted text #1 +3 lines]" when it had several lines. An empty box may show a hint ("Try ..."): not it."""
    box = next((l.strip() for l in reversed((text or "").splitlines()[-12:]) if l.strip().startswith("❯")), None)
    if box is None:
        return False
    typed = box[1:].strip()
    first = next((l.strip() for l in message.splitlines() if l.strip()), "")
    return typed.startswith("[Pasted text") or bool(first) and typed.startswith(first[:20])


def screen(pane: str, lines: int = 60) -> str:
    if not PANE.fullmatch(pane or ""):
        raise FsError("bad_request", "not a herdr pane")
    lines = max(5, min(int(lines), 400))
    return herdr("agent", "read", pane, "--source", "recent", "--lines", str(lines), "--format", "text",
                 timeout=10, as_json=False)


MODE_MARKS = (("auto", "auto mode on"), ("plan", "plan mode on"), ("accept edits", "accept edits on"),
              ("bypass", "bypass permissions on"), ("don't ask", "don't ask on"))
MODES = ("manual", "auto", "plan", "accept edits")  # what base switches a session to: never bypass
MODELS = ("fable", "opus", "sonnet", "haiku")  # /model's aliases
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def mode_of(text: str) -> str:
    """The permission mode, from Claude Code's indicator at the bottom of its screen ("⏵⏵ auto mode on · ...");
    Manual shows none."""
    tail = "\n".join((text or "").strip().splitlines()[-4:]).lower()
    return next((m for m, mark in MODE_MARKS if mark in tail), "manual")


def mode(pane: str, target: str | None = None) -> dict:
    """The session's permission mode; with a target, Shift+Tab (Claude Code's own key for it) until its screen shows
    that mode, a whole cycle at most."""
    if target is not None and target not in MODES:
        raise FsError("bad_request", f"base switches to {', '.join(MODES)} only")
    now = mode_of(screen(pane, 8))
    for _ in range(6):
        if target is None or now == target:
            break
        keys(pane, ["shift+tab"])
        time.sleep(0.4)
        now = mode_of(screen(pane, 8))
    return {"mode": now, "reached": target is None or now == target}


def command(pane: str, what: str, value: str) -> dict:
    """/model <alias> or /effort <level>, typed into the session like a reply: at once when it waits, else when it
    reads its next message."""
    if not ((what == "model" and value in MODELS) or (what == "effort" and value in EFFORTS)):
        raise FsError("bad_request", "not a model or an effort level base sets")
    return prompt(pane, f"/{what} {value}")


def keys(pane: str, keys: list[str]) -> dict:
    """Key presses for a question or approval dialog (1, 2, enter, esc, up, down...)."""
    if not PANE.fullmatch(pane or ""):
        raise FsError("bad_request", "not a herdr pane")
    keys = list(keys or [])
    if not keys or len(keys) > 20 or not all(KEY.fullmatch(k) for k in keys):
        raise FsError("bad_request", "bad keys")
    return herdr("agent", "send-keys", pane, *keys, timeout=10)


def close(pane: str) -> dict:
    """A session ended from base: its herdr pane closed, Claude Code in it too. Its transcript stays,
    among the past sessions, and resumes as any other."""
    if not PANE.fullmatch(pane or ""):
        raise FsError("bad_request", "not a herdr pane")
    return herdr("pane", "close", pane, timeout=15)
