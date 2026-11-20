"""base's command line.

    base hub [--dev]              run the hub (the site's server), on one computer
    base node                     run this computer's node (connects to the hub)
    base mcp                      the MCP server agents use to report (started by Claude Code)
    base key new                  create (or replace) your personal key: printed once, only its digest is kept
    base nodes add|list|remove    the computers allowed to connect, each with its own token
    base join <hub> --name <n>    set this computer's node.toml (asks for its token)
    base devices [--revoke ID]    the devices where the key was typed
    base report ...               report to base from a shell (what the MCP tools do)
    base check                    what this computer's node would share
    base serve hub node tunnel    keep them running, on Windows (started at logon by deploy/install.ps1)
    base statusline               Claude Code's status line (statusLine in its settings): context, limits, for base"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import __version__
from .config import load, state_dir, write_node


def hub_db():
    from .hub.db import DB

    cfg = load("hub.toml").get("hub") or {}
    return DB(Path(cfg.get("db") or state_dir() / "hub.db").expanduser())


def cmd_key(args) -> None:
    from .hub import auth

    db = hub_db()
    key = auth.new_key()
    db.set("key", auth.digest(key))
    if not args.keep_devices:
        db.run("UPDATE devices SET revoked = ? WHERE revoked IS NULL", time.time())
    db.event("you", "key_new", "personal key replaced")
    print("Your personal key (shown once: keep it in your password manager):\n")
    print(f"    {key}\n")
    print("Type it on base's login page, once per device." +
          ("" if args.keep_devices else " Devices logged in with the previous key were logged out.") +
          "\nA new device waits for your OK from a device in already; with none left, allow it here:"
          " `base devices`, then `base devices --allow <id>` (the code it shows must match).")


def cmd_nodes(args) -> None:
    from .hub import auth

    db = hub_db()
    if args.action == "add":
        token = auth.new_token()
        db.run("INSERT INTO nodes (name, token, created) VALUES (?, ?, ?) ON CONFLICT(name) DO UPDATE SET token = excluded.token",
               args.name, auth.digest(token), time.time())
        db.event("you", "node_add", args.name)
        if args.write:  # this computer's own node: the token goes straight into node.toml, never on screen
            listen = (load("hub.toml").get("hub") or {}).get("listen") or "127.0.0.1:8770"
            path = write_node(args.name, f"ws://{listen}/node", token)
            print(f"node {args.name!r} added; its token is in {path} (not shown)")
        else:
            print(f"Token for the node {args.name!r} (shown once). On that computer: base join <hub> --name {args.name}\n")
            print(f"    {token}\n")
    elif args.action == "remove":
        db.run("DELETE FROM nodes WHERE name = ?", args.name)
        print(f"removed {args.name}")
    else:
        for r in db.all("SELECT name, created, seen FROM nodes ORDER BY name"):
            seen = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["seen"])) if r["seen"] else "never"
            print(f"{r['name']:12} last seen {seen}")


def cmd_join(args) -> None:
    """This computer's node.toml, for a hub: the token is typed (not in the shell's history)."""
    import getpass

    token = getpass.getpass(f"Token for {args.name!r} (from base: Activity → Computers → Add, or `base nodes add {args.name}`): ").strip()
    if not token.startswith("node-"):
        sys.exit("base: that is not a node token (they start with node-)")
    path = write_node(args.name, args.hub, token)
    print(f"{path} written. Check what it shares ([roots]), then: deploy/install.sh node (Windows: deploy\\install.ps1 node)")


def cmd_devices(args) -> None:
    from .hub import auth

    db = hub_db()
    if args.revoke:
        db.run("UPDATE devices SET revoked = ? WHERE id = ?", time.time(), args.revoke)
        print(f"revoked device {args.revoke}")
        return
    auth.expire_waiting(db)
    if args.allow:  # a new device let in from the hub's computer itself: when no device is in to allow it
        d = db.one("SELECT name, code FROM devices WHERE id = ? AND approved IS NULL AND revoked IS NULL", args.allow)
        if d is None:
            raise SystemExit(f"base: no device waits under {args.allow} (allowed, refused, or it waited too long)")
        db.run("UPDATE devices SET approved = ? WHERE id = ?", time.time(), args.allow)
        db.event("you", "device_allowed", d["name"], data={"device": args.allow})
        print(f"allowed device {args.allow} ({d['name']}, code {d['code']})")
        return
    for r in db.all("SELECT id, name, ip, created, seen, revoked, approved, code FROM devices ORDER BY seen DESC"):
        seen = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["seen"]))
        state = ("  (revoked)" if r["revoked"] else
                 f"  (waiting for your OK, code {r['code']}: base devices --allow {r['id']})" if r["approved"] is None else "")
        print(f"{r['id']:4}  {r['name'][:30]:30}  {r['ip']:16}  seen {seen}" + state)


def cmd_report(args) -> None:
    from . import report

    a = vars(args)
    what = a["what"]
    if what == "status":
        r = report.send("status", summary=a["summary"], doing=a["doing"], next=a["next"], blocked=a["blocked"],
                        project=a["project"])
    elif what == "task":
        if a["task_action"] == "add":
            r = report.send("task_add", title=a["title"], body=a["body"], status=a["status"], parent=a["parent"],
                            project=a["project"])
        else:
            r = report.send("task_update", id=a["id"], status=a["status"], title=a["title"], note=a["note"])
    elif what == "tasks":
        r = report.send("tasks", all=a["all"] or None, project=a["project"])
    elif what == "ask":
        r = report.send("ask", question=a["question"], options=a["option"] or None, task=a["task"], project=a["project"])
    elif what == "result":
        r = report.send("result", title=a["title"], path=a["path"], url=a["url"], note=a["note"], task=a["task"],
                        project=a["project"])
    else:
        r = report.send("note", text=a["text"], task=a["task"], project=a["project"])
    print(json.dumps(r, indent=2, ensure_ascii=False))


def cmd_check(args) -> None:
    from .node import sessions
    from .node.client import Node

    node = Node(load("node.toml", required=True))
    print(f"node {node.name} -> {node.hub}")
    for r in node.files.info():
        print(f"  shares {r['name']}: {r['path']}" + ("" if r["exists"] else "  (missing)"))
    print(f"  herdr: {sessions.herdr_bin() or 'not installed'}")
    for s in sessions.live():
        print(f"  session {s.get('name') or s['id'][:8]:20} {s['status']:8} {s.get('cwd', '')}")
    print(f"  git repositories: {len(node.repos.find())}")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):  # Windows writes pipes with its ANSI code page, which lacks → and most names
        if hasattr(stream, "reconfigure"):  # None under pythonw
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="base", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("hub", help="run the hub")
    h.add_argument("--dev", action="store_true", help="no login from this computer itself (local testing)")
    sub.add_parser("node", help="run this computer's node")
    sub.add_parser("mcp", help="the MCP server for agents (stdio)")
    k = sub.add_parser("key", help="your personal key")
    k.add_argument("action", choices=["new"])
    k.add_argument("--keep-devices", action="store_true", help="keep the devices logged in")
    n = sub.add_parser("nodes", help="the computers allowed to connect")
    n.add_argument("action", choices=["add", "list", "remove"])
    n.add_argument("name", nargs="?")
    n.add_argument("--write", action="store_true", help="add: this computer's node; the token goes into node.toml")
    j = sub.add_parser("join", help="set this computer's node.toml for a hub (asks for the token)")
    j.add_argument("hub", help="wss://base.example.com/node, or ws://127.0.0.1:8770/node on the hub's computer")
    j.add_argument("--name", required=True, help="this computer's node name, as added on the hub")
    d = sub.add_parser("devices", help="the devices logged in")
    d.add_argument("--revoke", type=int, metavar="ID")
    d.add_argument("--allow", type=int, metavar="ID", help="let in a device waiting for your OK (its code must match)")
    sub.add_parser("check", help="what this computer's node would share")
    sv = sub.add_parser("serve", help="keep the hub, the node or the tunnel running (Windows: see deploy/install.ps1)")
    sv.add_argument("what", nargs="+", choices=["hub", "node", "tunnel"])
    sv.add_argument("--config", metavar="DIR", help="base's configuration folder, when not the usual one")
    sub.add_parser("statusline", help="Claude Code's status line: keeps each session's context and limits for base")

    r = sub.add_parser("report", help="report to base from a shell")
    rs = r.add_subparsers(dest="what", required=True)
    s = rs.add_parser("status")
    s.add_argument("summary")
    s.add_argument("--doing")
    s.add_argument("--next")
    s.add_argument("--blocked")
    t = rs.add_parser("task")
    ts = t.add_subparsers(dest="task_action", required=True)
    ta = ts.add_parser("add")
    ta.add_argument("title")
    ta.add_argument("--body")
    ta.add_argument("--status")
    ta.add_argument("--parent", type=int)
    tu = ts.add_parser("update")
    tu.add_argument("id", type=int)
    tu.add_argument("--status")
    tu.add_argument("--title")
    tu.add_argument("--note")
    tl = rs.add_parser("tasks")
    tl.add_argument("--all", action="store_true")
    q = rs.add_parser("ask")
    q.add_argument("question")
    q.add_argument("--option", action="append")
    q.add_argument("--task", type=int)
    res = rs.add_parser("result")
    res.add_argument("title")
    res.add_argument("--path")
    res.add_argument("--url")
    res.add_argument("--note")
    res.add_argument("--task", type=int)
    nt = rs.add_parser("note")
    nt.add_argument("text")
    nt.add_argument("--task", type=int)
    for sp in (s, ta, tl, q, res, nt):
        sp.add_argument("--project")
    for sp in (tu,):
        sp.set_defaults(project=None)

    args = p.parse_args()
    if args.cmd == "hub":
        from .hub.server import main as hub

        hub(dev=args.dev)
    elif args.cmd == "node":
        from .node.client import main as node

        node(load("node.toml", required=True))
    elif args.cmd == "mcp":
        from .mcp import main as mcp

        mcp()
    elif args.cmd == "key":
        cmd_key(args)
    elif args.cmd == "nodes":
        if args.action in ("add", "remove") and not args.name:
            p.error("a node name is needed")
        cmd_nodes(args)
    elif args.cmd == "join":
        cmd_join(args)
    elif args.cmd == "devices":
        cmd_devices(args)
    elif args.cmd == "check":
        cmd_check(args)
    elif args.cmd == "serve":
        from .serve import main as serve

        serve(args.what, args.config)
    elif args.cmd == "statusline":
        from .statusline import main as statusline

        statusline()
    elif args.cmd == "report":
        from .report import ReportError

        try:
            cmd_report(args)
        except ReportError as e:
            sys.exit(f"base: {e}")


if __name__ == "__main__":
    main()
