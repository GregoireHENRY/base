"""The plan's usage limits, as /usage shows them: the weekly limit, the per-model ones (Fable) and the 5-hour one, each
with its use and its reset. Asked of Anthropic's usage service with the login Claude Code keeps on this computer
(~/.claude/.credentials.json: the status line's data has no per-model limit, and nothing else
on the computer has it). The login is only read, only sent to Anthropic, never shown or kept elsewhere; Claude Code
renews it, base never does (an expired login: no answer until Claude Code has renewed it). The service is
undocumented for other programs: whatever it answers that is not understood is left out, and an error keeps the last
good answer with its time."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

log = logging.getLogger("base.node")
URL = "https://api.anthropic.com/api/oauth/usage"
EVERY = 180  # seconds between questions, doubled after a refusal (up to 30 min)


def _login() -> str | None:
    try:
        o = json.loads((Path.home() / ".claude" / ".credentials.json").read_text(encoding="utf-8"))["claudeAiOauth"]
    except (OSError, ValueError, KeyError, TypeError):
        return None  # not logged in here (on a Mac, the login is in the keychain)
    if not o.get("accessToken") or (o.get("expiresAt") or 0) / 1000 < time.time() + 30:
        return None
    return o["accessToken"]


def _epoch(s) -> float | None:
    try:
        return datetime.fromisoformat(str(s)).timestamp()
    except ValueError:
        return None


def windows(d: dict) -> list[dict]:
    """The answer's limits as [{label, percent, resets_at, severity}]: week, Fable week, 5h..."""
    out = []
    for lim in d.get("limits") or []:
        if not isinstance(lim, dict) or lim.get("percent") is None:
            continue
        kind, scope = lim.get("kind") or "", lim.get("scope") or {}
        model = ((scope.get("model") or {}).get("display_name")) if isinstance(scope, dict) else None
        if kind == "weekly_all":
            label = "week"
        elif model:
            label = model
        elif lim.get("group") == "session" or "five" in kind or "session" in kind:
            label = "5h"
        else:
            label = kind.replace("_", " ")
        out.append({"label": label, "percent": lim["percent"], "resets_at": _epoch(lim.get("resets_at")),
                    "severity": lim.get("severity") or "normal"})
    if not out:  # an older shape of the answer: its named windows
        for key, label in (("five_hour", "5h"), ("seven_day", "week")):
            w = d.get(key)
            if isinstance(w, dict) and w.get("utilization") is not None:
                out.append({"label": label, "percent": w["utilization"], "resets_at": _epoch(w.get("resets_at")),
                            "severity": "normal"})
    return out


class Plan:
    def __init__(self):
        self.windows: list[dict] | None = None
        self.at: float | None = None
        self.next = 0.0
        self.wait = EVERY

    def refresh(self) -> None:
        """Asks again when it is time (called often; asks every few minutes)."""
        if time.time() < self.next:
            return
        token = _login()
        if token is None:
            self.next = time.time() + EVERY
            return
        req = urllib.request.Request(URL, headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                                                   "anthropic-beta": "oauth-2025-04-20", "User-Agent": "base"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                self.windows, self.at, self.wait = windows(json.load(r)), time.time(), EVERY
        except urllib.error.HTTPError as e:
            self.wait = min(self.wait * 2, 1800) if e.code == 429 else EVERY
            log.info("plan usage: HTTP %s", e.code)
        except (OSError, ValueError) as e:
            log.info("plan usage: %s", e.__class__.__name__)
        self.next = time.time() + self.wait
