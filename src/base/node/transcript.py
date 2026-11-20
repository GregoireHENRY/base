"""A Claude Code transcript (one JSONL file per session) read as turns: your prompt, what the agent did, its answer.

The files only grow and some reach hundreds of MB, so each is parsed once, then only from where the last read stopped.
Kept per turn: the prompt, the agent's texts, one line per tool call, the questions it asked you (and your answers),
the messages that arrived while it worked, and notes (context compacted, recaps, background tasks). Thinking and tool
outputs are left out: they are the noise that buries what matters. A tool call's input and output are read back from
the file only when asked for (step), from where the index saw them."""

from __future__ import annotations

import json
import os
import re
import threading
from collections import OrderedDict
from pathlib import Path

TEXT_MAX = 16000
LINE_MAX = 160
TOOLS_KEPT = 5000
INPUT_MAX = 8000  # a step's input, per field
OUTPUT_MAX = 20000  # a step's output
SHOTS = {"image/png", "image/jpeg", "image/gif", "image/webp"}
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
CAVEAT = re.compile(r"<local-command-caveat>.*?</local-command-caveat>", re.S)
PASTED = re.compile(r'</?pasted_content(?:\s+id="[^"]*")?>')  # around pasted text (a reply typed in from base)
PEER_INTRO = re.compile(r"^\s*Another Claude session sent a message:\s*")
BASH_IN = re.compile(r"<bash-input>(.*?)</bash-input>", re.S)  # a command you ran with ! in the session
BASH_OUT = re.compile(r"<bash-std(?:out|err)>(.*?)</bash-std(?:out|err)>", re.S)
FROM_NAME = re.compile(r'<(?:cross-session|agent)-message\b[^>]*\bfrom-name="([^"]+)"')
TAGS = re.compile(r"</?[A-Za-z][\w-]*(?:\s[^<>]*)?>")
COMMAND = re.compile(r"<command-name>(.*?)</command-name>", re.S)
ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)
STDOUT = re.compile(r"<local-command-std(?:out|err)>(.*?)</local-command-std(?:out|err)>", re.S)
SUMMARY = re.compile(r"<summary>(.*?)</summary>", re.S)


def clip(s: str, n: int) -> str:
    s = s.strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def clean(text: str) -> str:
    """A message without what Claude Code adds to it for the model."""
    return PASTED.sub("", CAVEAT.sub("", REMINDER.sub("", text))).strip()


def untag(text: str) -> str:
    return TAGS.sub("", text).strip()


def content_text(content) -> tuple[str, int, bool]:
    """(text, number of images, holds tool results) of a message's content."""
    if isinstance(content, str):
        return content, 0, False
    texts, images, results = [], 0, False
    for b in content or []:
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "text":
            texts.append(b.get("text") or "")
        elif t == "image":
            images += 1
        elif t == "tool_result":
            results = True
    return "\n".join(texts), images, results


def result_text(block: dict) -> str:
    c = block.get("content")
    if isinstance(c, str):
        return c
    return "\n".join(b.get("text", "") for b in c or [] if isinstance(b, dict) and b.get("type") == "text")


def tool_line(name: str, inp) -> str:
    if not isinstance(inp, dict):
        return ""
    if name == "Bash":
        return clip(inp.get("description") or (inp.get("command") or "").split("\n", 1)[0], LINE_MAX)
    for k in ("description", "file_path", "notebook_path", "path", "pattern", "url", "query", "skill", "subject",
              "title", "to", "prompt"):
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            return clip(v.strip().split("\n", 1)[0], LINE_MAX)
    return clip(json.dumps(inp, ensure_ascii=False), LINE_MAX)


def step_input(inp) -> list[list[str]]:
    """A tool's input as [field, text] pairs (a command, a path, an edit's old and new text...), long ones clipped."""
    if not isinstance(inp, dict):
        return []
    return [[str(k), clip(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=1), INPUT_MAX)]
            for k, v in inp.items()]


def result_images(block: dict, most: int = 3) -> list[str]:
    """The images a tool result holds (a screenshot, an image read), as data: URLs."""
    c = block.get("content")
    out = []
    for b in c if isinstance(c, list) else []:
        src = (b.get("source") or {}) if isinstance(b, dict) and b.get("type") == "image" else {}
        data = src.get("data")
        if src.get("type") == "base64" and src.get("media_type") in SHOTS and isinstance(data, str) and len(data) < 3_000_000:
            out.append(f"data:{src['media_type']};base64,{data}")
            if len(out) == most:
                break
    return out


def brief(it: dict) -> dict:
    """What a turn did last, for one still running: a tool call (its line) or a text (its start)."""
    if it["t"] == "tool":
        return {"t": "tool", "name": it["name"], "s": it["s"]}
    return {"t": it["t"], "text": clip(it.get("text", ""), 200)}


def ask_items(inp) -> list[dict]:
    """AskUserQuestion's questions as they are: for base to show each with its options, to answer from the site."""
    out = []
    for q in (inp or {}).get("questions") or []:
        if isinstance(q, dict):
            out.append({"q": q.get("question") or "", "header": q.get("header") or "", "multi": bool(q.get("multiSelect")),
                        "options": [{"label": o.get("label") or "", "about": o.get("description") or ""}
                                    for o in q.get("options") or [] if isinstance(o, dict)]})
    return out


def questions(inp) -> str:
    """AskUserQuestion's questions, one per line, with their options."""
    out = []
    for q in (inp or {}).get("questions") or []:
        if not isinstance(q, dict):
            continue
        opts = " / ".join(o.get("label", "") for o in q.get("options") or [] if isinstance(o, dict))
        out.append(q.get("question", "") + (f"  ({opts})" if opts else ""))
    return "\n".join(out)


def notification(text: str) -> str:
    m = SUMMARY.search(text)
    return clip(untag(m.group(1) if m else text), 400)


def origin_kind(d: dict) -> str | None:
    o = d.get("origin")
    return o.get("kind") if isinstance(o, dict) else None


class Index:
    """One transcript, parsed incrementally into turns."""

    def __init__(self, path: Path, side: bool = False):
        self.path = Path(path)
        self.side = side  # a subagent's transcript: every line is a sidechain one
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.ino = None
        self.offset = 0
        self.turns: list[dict] = []
        self.title = ""
        self.name = ""
        self.cwd = ""
        self.last_at = ""
        self.tools: OrderedDict[str, dict] = OrderedDict()
        self.where: dict[str, list[int]] = {}  # tool call id -> [offset of its line, offset of its result's or -1]
        self.pos = -1  # offset of the line being fed

    def update(self) -> None:
        st = os.stat(self.path)
        if st.st_ino != self.ino or st.st_size < self.offset:
            self.reset()
            self.ino = st.st_ino
        if st.st_size == self.offset:
            return
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            for line in f:
                if not line.endswith(b"\n"):
                    break  # still being written
                self.pos = self.offset
                self.offset += len(line)
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    self.feed(d)

    # building turns

    def _open(self, prompt: dict, at: str) -> dict:
        t = {"i": len(self.turns), "at": at, "end": at, "prompt": prompt, "items": [], "ms": None}
        self.turns.append(t)
        return t

    def _add(self, item: dict, at: str) -> dict:
        if not self.turns:
            self._open({"kind": "none", "text": ""}, at)
        t = self.turns[-1]
        items = t["items"]
        if item["t"] == "text" and items and items[-1]["t"] == "text" and items[-1].get("mid") == item.get("mid"):
            items[-1]["text"] = clip(items[-1]["text"] + "\n\n" + item["text"], TEXT_MAX)
            item = items[-1]
        else:
            items.append(item)
        if at:
            t["end"] = at
        return item

    def feed(self, d: dict) -> None:
        typ = d.get("type")
        at = d.get("timestamp") or ""
        if at:
            self.last_at = at
        if d.get("cwd"):
            self.cwd = d["cwd"]
        if typ == "custom-title":
            self.title = d.get("customTitle") or self.title
        elif typ == "agent-name":
            self.name = d.get("agentName") or self.name
        elif typ == "summary":
            self.title = self.title or d.get("summary") or ""
        elif d.get("isSidechain") and not self.side:
            return
        elif typ == "user":
            self._user(d, at)
        elif typ == "assistant":
            self._assistant(d, at)
        elif typ == "attachment":
            self._attachment(d, at)
        elif typ == "system":
            self._system(d, at)

    def _user(self, d: dict, at: str) -> None:
        content = (d.get("message") or {}).get("content")
        text, images, results = content_text(content)
        if results:
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    if b.get("tool_use_id") in self.where:
                        self.where[b["tool_use_id"]][1] = self.pos
                    item = self.tools.get(b.get("tool_use_id"))
                    if item is None:
                        continue
                    if b.get("is_error"):
                        item["err"] = True
                    shots = sum(1 for x in b.get("content") or [] if isinstance(x, dict) and x.get("type") == "image") \
                        if isinstance(b.get("content"), list) else 0
                    if shots and item["t"] == "tool":
                        item["shots"] = shots  # images (screenshots) the page shows under the step, as the app does
                    if item["t"] == "ask":
                        item["answer"] = clip(clean(result_text(b)), 2000)
                    tur = d.get("toolUseResult")
                    if isinstance(tur, dict) and tur.get("agentId"):
                        item["agent"] = tur["agentId"]
            return
        if d.get("isCompactSummary"):
            self._add({"t": "summary", "text": clip(clean(text), TEXT_MAX)}, at)
            return
        kind = origin_kind(d)
        text = clean(text)
        if d.get("isMeta") and kind != "peer":  # another session's message that wakes the agent is a meta one too
            out = STDOUT.search(text)
            if out and untag(out.group(1)):
                self._note("command", untag(out.group(1)), at)
            return
        if not text and not images:
            return
        # after a turn has ended (its duration written), a message from another session or a background task's notice
        # wakes the agent: a turn of its own, whose answer is what follows. Kept in the ended turn instead, the agent's
        # reply became that turn's last text, and its real answer disappeared from Answers.
        ended = bool(self.turns) and self.turns[-1]["ms"] is not None
        if kind == "task-notification" or text.startswith("<task-notification>"):
            if ended:
                self._open({"kind": "notification", "text": notification(text)}, at)
            else:
                self._note("task", notification(text), at)
        elif kind == "peer" or text.startswith("<cross-session-message"):
            sender = FROM_NAME.search(text)
            text = PEER_INTRO.sub("", text)
            if ended:
                self._open({"kind": "peer", "text": clip(untag(text), TEXT_MAX), "from": sender.group(1) if sender else ""}, at)
            else:
                self._add({"t": "peer", "text": clip(untag(text), TEXT_MAX)}, at)
        elif "<command-name>" in text:
            m, a = COMMAND.search(text), ARGS.search(text)
            cmd = (m.group(1) + " " + (a.group(1) if a else "")).strip() if m else untag(text)
            self._open({"kind": "command", "text": clip(cmd, 400)}, at)
        elif STDOUT.search(text):
            out = untag(STDOUT.search(text).group(1))
            if out:
                self._note("command", out, at)
        elif BASH_IN.search(text):
            self._open({"kind": "command", "text": clip("! " + BASH_IN.search(text).group(1).strip(), 400)}, at)
        elif BASH_OUT.search(text):
            out = "\n".join(o.strip() for o in BASH_OUT.findall(text) if o.strip())
            if out:
                self._note("command", out, at)
        elif self.side and not self.turns:
            self._open({"kind": "task", "text": clip(text, TEXT_MAX), "images": images}, at)
        else:
            self._open({"kind": "user", "text": clip(text, TEXT_MAX), "images": images}, at)

    def _note(self, kind: str, text: str, at: str) -> None:
        text = clip(text, 2000)
        items = self.turns[-1]["items"] if self.turns else []
        if items and items[-1]["t"] == "note" and items[-1].get("kind") == kind and items[-1]["text"] == text:
            return
        self._add({"t": "note", "kind": kind, "text": text}, at)

    def _assistant(self, d: dict, at: str) -> None:
        msg = d.get("message") or {}
        mid = msg.get("id") or d.get("uuid")
        # what the agent tells you between its steps is kept as thinking shown as "updates": the Claude app shows it
        # as text, so does base (skipped as thinking, every such message was missing). Other thinking, the
        # agent's own reasoning, stays out.
        updates = d.get("thinkingDisplay") == "updates"
        for b in msg.get("content") or []:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "text" or (t == "thinking" and updates):
                text = (b.get("text") if t == "text" else b.get("thinking") or "").strip()
                if text:
                    self._add({"t": "text", "text": clip(text, TEXT_MAX), "mid": mid}, at)
            elif t == "tool_use":
                name = b.get("name") or "?"
                inp = b.get("input")
                if name == "AskUserQuestion":
                    item = self._add({"t": "ask", "text": questions(inp), "qs": ask_items(inp)}, at)
                else:
                    item = self._add({"t": "tool", "name": name, "s": tool_line(name, inp)}, at)
                    if b.get("id") and self.pos >= 0:
                        item["id"] = b["id"]
                        self.where[b["id"]] = [self.pos, -1]
                if b.get("id"):
                    self.tools[b["id"]] = item
                    if len(self.tools) > TOOLS_KEPT:
                        self.tools.popitem(last=False)

    def _attachment(self, d: dict, at: str) -> None:
        a = d.get("attachment") or {}
        if a.get("type") != "queued_command":
            return
        p = a.get("prompt")
        text = clean(p if isinstance(p, str) else content_text(p)[0])
        if not text:
            return
        kind = origin_kind(a)
        if kind == "task-notification" or a.get("commandMode") == "task-notification":
            self._note("task", notification(text), at)
        elif kind == "peer":
            self._add({"t": "peer", "text": clip(untag(text), TEXT_MAX)}, at)
        else:
            self._add({"t": "user", "text": clip(text, TEXT_MAX)}, at)

    def _system(self, d: dict, at: str) -> None:
        sub = d.get("subtype")
        content = d.get("content")
        content = content if isinstance(content, str) else ""
        if sub == "compact_boundary":
            self._note("compact", "Context compacted", at)
        elif sub == "away_summary" and content:
            self._add({"t": "recap", "text": clip(clean(content), TEXT_MAX)}, at)
        elif sub == "turn_duration":
            if self.turns:
                self.turns[-1]["ms"] = d.get("durationMs")
        elif sub == "local_command" and content:
            out = STDOUT.search(content)
            text = untag(out.group(1) if out else content)
            if text:
                self._note("command", text, at)
        elif sub == "scheduled_task_fire" and content:
            self._note("scheduled", untag(content), at)

    # reading

    def view(self, mode: str = "results", before: int | None = None, limit: int = 20) -> dict:
        """Turns [start, before) as the browser shows them.

        results: each prompt and the turn's answer (its last text), plus what needs you (questions, messages, recaps);
        conversation: every text, no tool calls; full: everything kept, tool calls as one line each."""
        with self.lock:
            self.update()
            n = len(self.turns)
            end = n if before is None else max(0, min(int(before), n))
            start = max(0, end - max(1, int(limit)))
            out = []
            for t in self.turns[start:end]:
                items = t["items"]
                final = next((it["text"] for it in reversed(items) if it["t"] == "text"), "")
                if mode == "results":
                    shown = [it for it in items if it["t"] in ("user", "peer", "ask", "recap")]
                elif mode == "conversation":
                    shown = [it for it in items if it["t"] != "tool"]
                else:
                    shown = items
                out.append({"i": t["i"], "at": t["at"], "end": t["end"], "ms": t["ms"], "prompt": t["prompt"],
                            "final": final, "steps": sum(1 for it in items if it["t"] == "tool"),
                            "last": brief(items[-1]) if items else None,
                            "items": [{k: v for k, v in it.items() if k != "mid"} for it in shown]})
            return {"turns": out, "start": start, "total": n, "title": self.title, "name": self.name, "cwd": self.cwd,
                    "last_at": self.last_at, "size": self.offset}

    def step(self, tid: str) -> dict:
        """One tool call in full, read back from the file: what it was given and what came back (not yet: running)."""
        with self.lock:
            self.update()
            where = self.where.get(tid)
        if where is None:
            raise KeyError(tid)
        use, res = where
        with open(self.path, "rb") as f:
            f.seek(use)
            d = json.loads(f.readline())
            block = next((b for b in (d.get("message") or {}).get("content") or []
                          if isinstance(b, dict) and b.get("id") == tid), {})
            out = {"name": block.get("name") or "?", "input": step_input(block.get("input")), "done": res >= 0,
                   "err": False, "output": "", "images": []}
            if res >= 0:
                f.seek(res)
                r = json.loads(f.readline())
                rb = next((b for b in (r.get("message") or {}).get("content") or []
                           if isinstance(b, dict) and b.get("tool_use_id") == tid), {})
                out |= {"err": bool(rb.get("is_error")), "output": clip(clean(result_text(rb)), OUTPUT_MAX),
                        "images": result_images(rb)}
        return out


def subagents(path: Path) -> list[dict]:
    """The subagents a session started, from <session>/subagents/agent-<id>.jsonl, oldest first."""
    folder = path.with_suffix("") / "subagents"
    out = []
    if not folder.is_dir():
        return out
    for f in sorted(folder.glob("agent-*.jsonl"), key=lambda f: f.stat().st_mtime):
        prompt = ""
        try:
            with open(f, "rb") as fh:
                for i, line in enumerate(fh):
                    if i > 50:
                        break
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    if d.get("type") == "user":
                        text, _, results = content_text((d.get("message") or {}).get("content"))
                        if text and not results:
                            prompt = clip(clean(text), 300)
                            break
        except OSError:
            continue
        st = f.stat()
        out.append({"id": f.stem[len("agent-"):], "mtime": st.st_mtime, "size": st.st_size, "prompt": prompt})
    return out
