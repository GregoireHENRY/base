"""Claude Code's status line, kept for base: Claude Code runs `base statusline` for each session on each update, with
the session's state as JSON on stdin (https://code.claude.com/docs/en/statusline.md). The only documented place where
a session's context use and the account's 5-hour and weekly use reach a program. Saved per session in
<state>/statusline/<session>.json for the node to report; one short line printed for the terminal.

Fast and quiet: Claude Code cancels a run when a newer update comes, and a status line that fails shows nothing."""

from __future__ import annotations

import json
import os
import re
import sys
import time

from .config import state_dir

SESSION = re.compile(r"[0-9a-fA-F-]{8,64}")
KEEP_DAYS = 7


def folder():
    return state_dir() / "statusline"


def pct(x) -> str:
    return f"{round(x)}%" if isinstance(x, (int, float)) else ""


def line(d: dict) -> str:
    """ctx 34% · 5h 12% · week 40%: what is known of it."""
    parts = []
    model = (d.get("model") or {}).get("display_name")
    if model:
        parts.append(model)
    ctx = (d.get("context_window") or {}).get("used_percentage")
    if ctx is not None:
        parts.append(f"ctx {pct(ctx)}")
    limits = d.get("rate_limits") or {}
    for key, label in (("five_hour", "5h"), ("seven_day", "week")):
        w = limits.get(key) or {}
        if w.get("used_percentage") is not None:
            parts.append(f"{label} {pct(w['used_percentage'])}")
    return " · ".join(parts)


def main() -> None:
    try:
        raw = sys.stdin.buffer.read()
        d = json.loads(raw.decode("utf-8", "replace") or "{}")
    except ValueError:
        return
    if not isinstance(d, dict):
        return
    sid = str(d.get("session_id") or "")
    if SESSION.fullmatch(sid):
        try:
            out = folder()
            out.mkdir(parents=True, exist_ok=True)
            tmp = out / f"{sid}.{os.getpid()}.tmp"
            tmp.write_text(json.dumps(d | {"at": time.time()}), encoding="utf-8")
            os.replace(tmp, out / f"{sid}.json")
        except OSError:
            pass  # the line still shows
    try:
        print(line(d))
    except (OSError, ValueError):
        pass


def latest(max_age: float = 36 * 3600) -> dict:
    """What the newest status lines say: per session (context, model, effort), and the account's limits from the
    freshest one that has them (5-hour and weekly use, each with its reset time; windows already reset dropped)."""
    sessions, limits, limits_at = {}, None, 0.0
    now = time.time()
    try:
        files = list(folder().glob("*.json"))
    except OSError:
        files = []
    for p in files:
        try:
            st = p.stat()
            if now - st.st_mtime > KEEP_DAYS * 86400:
                p.unlink(missing_ok=True)
                continue
            if now - st.st_mtime > max_age:
                continue
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        cw = d.get("context_window") or {}
        sessions[p.stem] = {
            "ctx": cw.get("used_percentage"), "ctx_size": cw.get("context_window_size"),
            "model": (d.get("model") or {}).get("display_name") or (d.get("model") or {}).get("id"),
            "effort": (d.get("effort") or {}).get("level"), "at": d.get("at")}
        rl = d.get("rate_limits")
        if isinstance(rl, dict) and rl and (d.get("at") or 0) > limits_at:
            limits, limits_at = rl, d.get("at") or 0
    if limits:
        limits = {k: w for k, w in limits.items()
                  if isinstance(w, dict) and not (w.get("resets_at") and w["resets_at"] < now)}
    return {"sessions": sessions, "limits": limits or None, "limits_at": limits_at or None}
