"""base's MCP server: the tools Claude Code agents use to report to base (stdio, JSON-RPC 2.0, one message a line).

Registered once per computer, for every session:
    claude mcp add --scope user base -- ~/.local/bin/uv --directory ~/projects/base run base mcp
Its instructions (below) reach every agent, so no project needs its own: each reports where it stands, its tasks, its
questions for the user and its results, and base shows them in one place."""

from __future__ import annotations

import json
import sys

from . import __version__, report

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

INSTRUCTIONS = """\
base is the user's control room: one page, on their phone or any computer, showing every project's state, tasks, \
questions and results, across their computers. Keep it informed as you work, briefly:
- report_status when you start substantial work, when the plan changes, and before ending a turn that moved things: \
a short summary, what you are doing, what comes next, what blocks you.
- add_task for each distinct piece of work you start or plan (status doing or todo, subtasks with parent); \
update_task as it moves. Finished work the user should look at goes to review, the rest to done. list_tasks first \
to reuse existing tasks rather than duplicating them.
- ask_user when only the user can unblock you (a decision, an access, a missing fact), then end your turn: they \
answer from base, and the answer is typed into this session. A step only they can take (on a site, in an app, on \
one of their accounts) is a task in input instead, its title saying what to do: base offers them Done, not an \
answer box.
- post_result for each result worth seeing (a plot, a simulation, a PDF, a page), with its path or URL, and with \
the task it belongs to: the task then shows it, with a link to open it.
- In a task or a note, name each file by its full path (~/... or absolute) and each page by its full URL: base \
makes them links the user can click, a file opening in Files.
- The user may link related tasks (list_tasks shows them under related; get_task reads one whole). Work on a linked \
task with the others in mind: what you find for one may serve another, and nothing done for one should undo \
another. base tells the other tasks' agents of your notes, status changes and results on it, and tells you of theirs.
The project is found from your session's folder; pass project only to report on another one. Keep texts short and \
concrete: the user often reads them on a phone."""

PROJECT = {"type": "string", "description": "Project id; leave out for this session's project."}
STATUS = {"type": "string", "enum": ["todo", "doing", "blocked", "input", "review", "done"]}
TASK = {"type": "integer", "description": "Task id on base."}

TOOLS = [
    {"name": "report_status",
     "description": "Tell base where this project stands: a short summary, what you are doing, what comes next, "
                    "what blocks you. Replaces your previous status for this project.",
     "inputSchema": {"type": "object", "required": ["summary"], "properties": {
         "summary": {"type": "string", "description": "Two or three sentences: where things stand."},
         "doing": {"type": "string"}, "next": {"type": "string"},
         "blocked": {"type": "string", "description": "What blocks you, if anything (shown in the user's inbox)."},
         "project": PROJECT}}},
    {"name": "add_task",
     "description": "Add a task to this project's board on base. Returns its id.",
     "inputSchema": {"type": "object", "required": ["title"], "properties": {
         "title": {"type": "string"}, "body": {"type": "string", "description": "Details, in Markdown."},
         "status": STATUS | {"description": "Default todo."}, "parent": TASK | {"description": "For a subtask."},
         "project": PROJECT}}},
    {"name": "update_task",
     "description": "Move a task (todo, doing, blocked, input, review, done), rename it, or add a note to it.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {
         "id": TASK, "status": STATUS, "title": {"type": "string"}, "body": {"type": "string"},
         "note": {"type": "string", "description": "A short note added to the task."}}}},
    {"name": "list_tasks",
     "description": "This project's tasks on base: open ones, and the last done ones; each with the ids of the "
                    "tasks the user linked to it (related).",
     "inputSchema": {"type": "object", "properties": {
         "all": {"type": "boolean", "description": "Every project's tasks."}, "project": PROJECT}}},
    {"name": "get_task",
     "description": "One task on base whole: its details, status, agent, the tasks linked to it and its last comments.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {"id": TASK}}},
    {"name": "ask_user",
     "description": "Ask the user something only they can answer. It shows in their inbox on base; their answer will "
                    "be typed into this session. End your turn after asking.",
     "inputSchema": {"type": "object", "required": ["question"], "properties": {
         "question": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}},
         "task": TASK | {"description": "The task this is about, if any."}, "project": PROJECT}}},
    {"name": "post_result",
     "description": "Show a result on base: a plot, a simulation output, a PDF, a page.",
     "inputSchema": {"type": "object", "required": ["title"], "properties": {
         "title": {"type": "string"}, "path": {"type": "string", "description": "File path (absolute or relative)."},
         "url": {"type": "string"}, "note": {"type": "string"}, "task": TASK, "project": PROJECT}}},
    {"name": "note",
     "description": "Add a short note to the project's activity on base, or to a task.",
     "inputSchema": {"type": "object", "required": ["text"], "properties": {
         "text": {"type": "string"}, "task": TASK, "project": PROJECT}}},
]

ACTIONS = {"report_status": "status", "add_task": "task_add", "update_task": "task_update", "list_tasks": "tasks",
           "get_task": "task_get", "ask_user": "ask", "post_result": "result", "note": "note"}


def call(name: str, args: dict) -> str:
    action = ACTIONS.get(name)
    if action is None:
        raise ValueError(f"unknown tool {name}")
    return json.dumps(report.send(action, **args), ensure_ascii=False)


def reply(mid, result=None, error=None) -> None:
    msg = {"jsonrpc": "2.0", "id": mid}
    msg |= {"error": error} if error else {"result": result}
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def main() -> None:
    # Claude Code speaks UTF-8; on Windows, Python would decode the pipe with the ANSI code page (é garbled, 火 fatal)
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply(None, error={"code": -32700, "message": "parse error"})
            continue
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:
            continue  # a notification
        if method == "initialize":
            asked = params.get("protocolVersion")
            reply(mid, {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                        "capabilities": {"tools": {}}, "serverInfo": {"name": "base", "version": __version__},
                        "instructions": INSTRUCTIONS})
        elif method == "tools/list":
            reply(mid, {"tools": TOOLS})
        elif method == "tools/call":
            try:
                text, err = call(params.get("name", ""), params.get("arguments") or {}), False
            except Exception as e:  # noqa: BLE001 - the agent sees the error and carries on
                text, err = f"base: {e}", True
            reply(mid, {"content": [{"type": "text", "text": text}], "isError": err})
        elif method == "ping":
            reply(mid, {})
        else:
            reply(mid, error={"code": -32601, "message": f"unknown method {method}"})
