"""The projects (projects.toml next to hub.toml): what each is, its links, where it lives on each computer, which
agents work on it, where its results and papers are.

    [[project]]
    id = "sim"                          # short, unique: used in links and by the agents' reports
    name = "sim"
    area = "work"                       # work or personal
    about = "Numerical model and its simulations"
    links = { site = "https://sim.example.com" }
    paths = { work = "~/projects/sim", home = "~/projects/sim" }   # by node name
    agents = ["work-sim", "home-sim"]                              # session names
    results = ["out/*.png", "out/**/*.svg"]   # newest files matching, under each path ('**/' crosses folders)
    papers = ["main.pdf"]

A session belongs to the project naming it in agents, else to the project whose path holds the session's folder.

Paths come from each computer in its own style, whatever the hub runs on: /Users/alex/x from a Mac, C:\\projects\\x
(or C:/projects/x) from Windows, where case does not matter. They are compared with within() and same(), never as
plain strings or with the hub's own Path."""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path, PurePosixPath, PureWindowsPath

ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,40}")
WINDOWS = re.compile(r"[A-Za-z]:(?:[\\/]|\Z)|\\\\")  # C:\, C:/, C: or \\server\share
TABLE = re.compile(r"\s*\[")  # a table's header: [[project]], or any other
AGENTS = re.compile(r"(\s*)agents\s*=\s*\[[^\]\n]*\](\s*#[^\n]*)?(\r?\n)?")


def load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, "rb") as f:
        data = tomllib.load(f)
    out = []
    for p in data.get("project") or []:
        if not isinstance(p, dict) or not ID.fullmatch(str(p.get("id", ""))):
            continue
        out.append({"id": p["id"], "name": p.get("name") or p["id"], "area": p.get("area") or "work",
                    "about": p.get("about") or "", "links": p.get("links") or {}, "paths": p.get("paths") or {},
                    "agents": p.get("agents") or [], "results": p.get("results") or [],
                    "papers": p.get("papers") or []})
    return out


def expand(path: str, home: str | None) -> str:
    if path.startswith("~") and home:
        return home.rstrip("/\\") + path[1:]
    return path


def windows(path: str) -> bool:
    return bool(WINDOWS.match(path or ""))


def slashed(path: str) -> str:
    """The path with / between its parts; a Windows path's \\ become /, its case is kept."""
    return path.replace("\\", "/") if windows(path) else path


def within(path: str, base: str) -> str | None:
    """path relative to base, with / ("" for base itself), or None when it lies outside. Windows paths compare
    without case, as Windows does; C:\\x and C:/x are the same."""
    p, b = slashed(path).rstrip("/"), slashed(base).rstrip("/")
    kp, kb = (p.lower(), b.lower()) if windows(path) and windows(base) else (p, b)
    if kp == kb:
        return ""
    if kp.startswith(kb + "/"):
        return p[len(b) + 1:]
    return None


def same(a: str, b: str) -> bool:
    return within(a, b) == ""


def absolute(path: str, cwd: str) -> str:
    """A path an agent gave, absolute or relative to its folder, made absolute in its computer's style: Path would
    take the hub's (a Mac's /Users/... joined on a Windows hub comes out with \\)."""
    flavour = PureWindowsPath if windows(cwd) or windows(path) else PurePosixPath
    return str(flavour(cwd or "/", path))


def project_of(projects: list[dict], node: str, cwd: str, name: str, home: str | None, title: str = "") -> str | None:
    for n in (name, title):  # its registry name, or the title the Claude app shows (home-main)
        for p in projects:
            if n and n in p["agents"]:
                return p["id"]
    best, depth = None, -1
    for p in projects:
        path = p["paths"].get(node)
        if not path or not cwd:
            continue
        path = slashed(expand(path, home)).rstrip("/")
        if within(cwd, path) is not None and len(path) > depth:
            best, depth = p["id"], len(path)
    return best


def guess_id(cwd: str) -> str:
    """A project id for a folder no project claims: its name, lowercased."""
    folder = slashed(cwd or "").rstrip("/").rsplit("/", 1)[-1]
    name = re.sub(r"[^a-z0-9_-]+", "-", (folder or "misc").lower()).strip("-") or "misc"
    return name[:40]


# Changed from the site (rename a project, give a session to one): projects.toml edited a line at a
# time, the rest (comments, order, spacing, line ends) as it was, and written only once it reads back as meant.

class EditError(ValueError):
    """An edit projects.toml cannot take that way: said to the user, who can make it by hand."""


def _value(line: str):
    return next(iter(tomllib.loads(line).values()))


def _tables(lines: list[str]) -> list[tuple[str | None, int, int]]:
    """Each [[project]]: its id, its first line, the line past its last."""
    out = []
    for i, line in enumerate(lines):
        if line.strip().startswith("[[project]]"):
            end = next((j for j in range(i + 1, len(lines)) if TABLE.match(lines[j])), len(lines))
            pid = None
            for j in range(i + 1, end):
                if re.match(r"\s*id\s*=", lines[j]):
                    try:
                        pid = str(_value(lines[j]))
                    except (tomllib.TOMLDecodeError, StopIteration):
                        pid = None
            out.append((pid, i, end))
    return out


def _key(lines: list[str], start: int, end: int, key: str) -> int | None:
    return next((j for j in range(start + 1, end) if re.match(rf"\s*{key}\s*=", lines[j])), None)


def _last(lines: list[str], start: int, end: int) -> int:
    """The line after a table's last key: where a new key goes (before the blank lines and comments that follow)."""
    j = end
    while j > start + 1 and (not lines[j - 1].strip() or lines[j - 1].lstrip().startswith("#")):
        j -= 1
    return j


def _read(path: Path) -> tuple[list[str], str]:
    with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    lines = text.splitlines(keepends=True)
    eol = "\r\n" if "\r\n" in text else "\n"
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += eol
    return lines, eol


def _write(path: Path, lines: list[str], check) -> None:
    text = "".join(lines)
    try:
        projects = load_text(text)
    except tomllib.TOMLDecodeError as e:
        raise EditError(f"projects.toml would no longer read ({e}): nothing changed") from None
    if not check(projects):
        raise EditError("projects.toml did not take the change as meant: nothing changed, edit it by hand")
    tmp = path.with_name(path.name + ".base-new")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp, path)


def load_text(text: str) -> list[dict]:
    data = tomllib.loads(text)
    return [{"id": p["id"], "name": p.get("name") or p["id"], "agents": p.get("agents") or []}
            for p in data.get("project") or [] if isinstance(p, dict) and ID.fullmatch(str(p.get("id", "")))]


def rename(path: Path, pid: str, name: str) -> None:
    name = " ".join(name.split())[:80]
    if not name:
        raise EditError("a name, please")
    lines, eol = _read(path)
    table = next((t for t in _tables(lines) if t[0] == pid), None)
    if table is None:
        raise EditError(f"{pid} is not in projects.toml: only its projects are renamed here")
    _, start, end = table
    j = _key(lines, start, end, "name")
    indent = re.match(r"\s*", lines[j] if j is not None else lines[start + 1] if start + 1 < end else "").group(0)
    line = f"{indent}name = {json.dumps(name, ensure_ascii=False)}{eol}"
    if j is not None:
        lines[j] = line
    else:
        k = _key(lines, start, end, "id")
        lines.insert((k if k is not None else start) + 1, line)
    _write(path, lines, lambda ps: any(p["id"] == pid and p["name"] == name for p in ps))


def assign(path: Path, agent: str, pid: str | None) -> None:
    """A session (by its name) to a project: out of every other's agents, into this one's (None: to none, its folder
    decides again)."""
    agent = agent.strip()
    if not agent:
        raise EditError("this session has no name to give a project")
    lines, eol = _read(path)
    tables = _tables(lines)
    if pid is not None and pid not in {t[0] for t in tables}:
        raise EditError(f"{pid} is not in projects.toml: only its projects take sessions")
    for tid, start, end in reversed(tables):  # from the end: an inserted line moves none of the others
        j = _key(lines, start, end, "agents")
        if j is not None:
            m = AGENTS.fullmatch(lines[j])
            if m is None:
                raise EditError(f"{tid}'s agents span several lines in projects.toml: change them there by hand")
            agents = [a for a in _value(lines[j]) if a != agent]
            if tid == pid:
                agents.append(agent)
            lines[j] = f"{m.group(1)}agents = [{', '.join(json.dumps(a, ensure_ascii=False) for a in agents)}]{m.group(2) or ''}{m.group(3) or eol}"
        elif tid == pid:
            k = _last(lines, start, end)
            indent = re.match(r"\s*", lines[start + 1] if start + 1 < end else "").group(0)
            lines.insert(k, f"{indent}agents = [{json.dumps(agent, ensure_ascii=False)}]{eol}")
    _write(path, lines, lambda ps: [p["id"] for p in ps if agent in p["agents"]] == ([pid] if pid else []))
