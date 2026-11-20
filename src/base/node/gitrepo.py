"""The git repositories in the shared folders: where each stands (branch, commits not pushed, changes not committed),
its commits, and their diffs.

Read-only: never fetches, commits or pushes, and never takes git's index lock (GIT_OPTIONAL_LOCKS=0), so an agent
committing in the same repository at the same moment is not disturbed. "Pushed" is as of the last fetch: a commit is
pushed when a remote-tracking branch holds it."""

from __future__ import annotations

import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .files import SKIP, Files, FsError

ENV = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat"}
GIT = ("git", "-c", "core.quotepath=off", "-c", "color.ui=never", "-c", "log.showSignature=false")
HASH = re.compile(r"[0-9a-f]{4,64}")
PATCH_MAX = 1_500_000
SEP, END = "\x1f", "\x1e"
FIND_DEPTH = 3  # ~/projects/org/repo is three levels below a shared home folder


class GitError(FsError):
    def __init__(self, message: str):
        super().__init__("git", message)


def git(repo: Path, *args: str, timeout: float = 30) -> str:
    try:
        r = subprocess.run([*GIT, "-C", str(repo), *args], capture_output=True, timeout=timeout, env=ENV)
    except subprocess.TimeoutExpired:
        raise GitError(f"git {args[0]} took longer than {timeout:.0f} s") from None
    if r.returncode != 0:
        raise GitError(r.stderr.decode("utf-8", "replace").strip()[:400] or f"git {args[0]} failed")
    return r.stdout.decode("utf-8", "replace")


def redact(url: str) -> str:
    return re.sub(r"//[^/@]*@", "//", url)


def numstat(out: str) -> list[dict]:
    files = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            a, d = parts[0], parts[1]
            files.append({"path": "\t".join(parts[2:]), "added": None if a == "-" else int(a),
                          "deleted": None if d == "-" else int(d)})
    return files


class Repos:
    def __init__(self, files: Files):
        self.files = files
        self._found: tuple[float, list[tuple[str, str]]] | None = None

    def find(self, max_age: float = 300) -> list[tuple[str, str]]:
        """(root, path) of every repository in the roots, the roots' own folders included, FIND_DEPTH levels deep."""
        if self._found and time.time() - self._found[0] < max_age:
            return self._found[1]
        found = []
        for name, base in self.files.roots.items():
            stack = [(base, 0)]
            while stack:
                d, depth = stack.pop()
                try:
                    with os.scandir(d) as it:
                        entries = list(it)
                except OSError:
                    continue
                if any(e.name == ".git" for e in entries):
                    rel = d.relative_to(base).as_posix()
                    found.append((name, "" if rel == "." else rel))
                    continue
                if depth >= FIND_DEPTH:
                    continue
                inner = d.relative_to(base).parts
                for e in entries:
                    if (e.name.startswith(".") or e.name in SKIP or self.files.denied(e.name)
                            or self.files.hidden(name, (*inner, e.name))):
                        continue
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append((Path(e.path), depth + 1))
                    except OSError:
                        pass
        found.sort()
        self._found = (time.time(), found)
        return found

    def path(self, root: str, rel: str) -> Path:
        p = self.files.resolve(root, rel)
        if not (p / ".git").exists():
            raise GitError("not a git repository")
        return p

    def status(self, root: str, rel: str) -> dict:
        st = {"root": root, "path": rel, "name": rel.rsplit("/", 1)[-1] or root, "branch": None, "upstream": None,
              "ahead": 0, "behind": 0, "changed": 0, "untracked": 0, "conflicts": 0, "unpushed": 0,
              "local_only": False, "remotes": [], "last": None, "fetched": None, "error": None}
        try:
            p = self.path(root, rel)
            oid = None
            for line in git(p, "status", "--porcelain=v2", "--branch").splitlines():
                if line.startswith("# branch.oid "):
                    oid = line[13:]
                elif line.startswith("# branch.head "):
                    st["branch"] = line[14:]
                elif line.startswith("# branch.upstream "):
                    st["upstream"] = line[18:]
                elif line.startswith("# branch.ab "):
                    a, b = line[12:].split()
                    st["ahead"], st["behind"] = int(a), -int(b)
                elif line.startswith(("1 ", "2 ")):
                    st["changed"] += 1
                elif line.startswith("u "):
                    st["conflicts"] += 1
                elif line.startswith("? "):
                    st["untracked"] += 1
            remotes: dict[str, str] = {}
            for line in git(p, "remote", "-v").splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    remotes.setdefault(parts[0], redact(parts[1]))
            st["remotes"] = [{"name": n, "url": u} for n, u in remotes.items()]
            st["local_only"] = not remotes
            if oid and oid != "(initial)":
                if remotes:
                    st["unpushed"] = int(git(p, "rev-list", "--count", "HEAD", "--not", "--remotes").strip() or 0)
                h, ct, an, subject = git(p, "log", "-1", f"--format=%H{SEP}%ct{SEP}%an{SEP}%s").rstrip("\n").split(SEP, 3)
                st["last"] = {"hash": h, "at": int(ct), "author": an, "subject": subject}
            fetch_head = p / ".git" / "FETCH_HEAD"
            if fetch_head.is_file():
                st["fetched"] = fetch_head.stat().st_mtime
        except FsError as e:
            st["error"] = str(e)
        return st

    def all(self) -> list[dict]:
        found = self.find()
        with ThreadPoolExecutor(max_workers=8) as pool:
            return list(pool.map(lambda rp: self.status(*rp), found))

    def log(self, root: str, path: str, skip: int = 0, limit: int = 50) -> dict:
        p = self.path(root, path)
        fmt = SEP.join(["%H", "%h", "%an", "%at", "%s", "%D", "%P"]) + END
        try:
            out = git(p, "log", f"--format={fmt}", f"--skip={int(skip)}", f"--max-count={int(limit)}", "HEAD")
        except GitError:
            return {"commits": [], "more": False, "local_only": False}
        local_only = not git(p, "remote").strip()
        unpushed = set() if local_only else set(git(p, "rev-list", "HEAD", "--not", "--remotes", "--max-count=5000").split())
        commits = []
        for rec in out.split(END):
            rec = rec.strip("\n")
            if not rec:
                continue
            h, short, an, at, subject, refs, parents = rec.split(SEP)
            commits.append({"hash": h, "short": short, "author": an, "at": int(at), "subject": subject, "refs": refs,
                            "merge": len(parents.split()) > 1, "pushed": not local_only and h not in unpushed})
        return {"commits": commits, "more": len(commits) == int(limit), "local_only": local_only}

    def show(self, root: str, path: str, commit: str) -> dict:
        if not HASH.fullmatch(commit or ""):
            raise GitError("not a commit hash")
        p = self.path(root, path)
        meta = git(p, "show", "-s", f"--format=%H{SEP}%an{SEP}%at{SEP}%cn{SEP}%ct{SEP}%P{SEP}%D{SEP}%B", commit)
        h, an, at, cn, ct, parents, refs, body = meta.split(SEP, 7)
        files = numstat(git(p, "show", "--format=", "--numstat", "-M", "--no-ext-diff", commit))
        patch = git(p, "show", "--format=", "--patch", "-M", "--no-ext-diff", "--no-color", commit, timeout=60)
        remotes = bool(git(p, "remote").strip())
        pushed = remotes and bool(git(p, "branch", "-r", "--contains", h).strip())
        return {"hash": h, "author": an, "at": int(at), "committer": cn, "committed": int(ct), "parents": parents.split(),
                "refs": refs, "message": body.strip(), "files": files, "pushed": pushed, "local_only": not remotes,
                "patch": patch[:PATCH_MAX], "truncated": len(patch) > PATCH_MAX}

    def diff(self, root: str, path: str) -> dict:
        """What is not committed: changes to tracked files (against HEAD) and the untracked files."""
        p = self.path(root, path)
        try:
            git(p, "rev-parse", "--verify", "--quiet", "HEAD")
            against = ["HEAD"]
        except GitError:
            against = ["--cached"]
        files = numstat(git(p, "diff", *against, "--numstat", "-M", "--no-ext-diff"))
        patch = git(p, "diff", *against, "--patch", "-M", "--no-ext-diff", "--no-color", timeout=60)
        untracked = git(p, "ls-files", "--others", "--exclude-standard").splitlines()
        return {"files": files, "untracked": untracked[:500], "untracked_total": len(untracked),
                "patch": patch[:PATCH_MAX], "truncated": len(patch) > PATCH_MAX}
