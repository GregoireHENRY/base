"""The folders a computer shares with base: listing, reading, writing, and the newest files matching some patterns.

Only the configured roots are reachable: never through '..', never through a link leading out of a root. Private names
(keys, credentials, .env files...) are never listed, read or written, whatever the roots say. A save goes through a
temporary file, refuses to overwrite a file that changed since it was opened, and keeps a copy of what it replaces."""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import heapq
import mimetypes
import os
import re
import secrets
import shutil
import stat
import time
from pathlib import Path

from ..config import config_dir

# The Android app serves the phone's storage through the same checks, in Java
# (android/src/io/github/gregoirehenry/base/Files.java): a change to DENY, PRIVATE or the ways a path is refused here
# belongs there too.
DENY = (
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".cloudflared", ".netrc", ".pgpass", ".git-credentials",
    ".password-store", "keychains", "*.pem", "*.key", "*.p12", "*.pfx", "*.kdbx", "*.keychain", "*.keychain-db",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", ".env", ".env.*", "*.env", "secrets.*", "*.secret", "*.secrets",
    "credentials", "credentials.*", "*.token", "*.tokens",
    # (before opening hidden places) Claude Code's login, files named like tokens, the usual
    # tools' token files, PuTTY keys, and the browsers' saved passwords, cards and cookies (Firefox, Chrome, Edge)
    ".credentials.json", "*token", "*tokens", "auth.json", ".npmrc", ".pypirc", "*.ppk",
    "key4.db", "logins.json", "login data", "web data", "cookies", "cookies.sqlite",
    # base's own node.toml: this computer's node token, in plain text. Keeping its folder private is not enough: allow
    # opens a private place whole, and allow = [".*"] opened ~/.config, node.toml with it
    "node.toml",
    # Android's adb private key (~/.android/adbkey): it unlocks every phone that trusted this computer for USB
    # debugging; opened the same way with ~/.android
    "adbkey",
)
# Private places, as patterns relative to each shared folder (see glob): with a whole home folder shared, its hidden
# entries (.ssh, .config, .claude, shell histories...), macOS's Library (mail, keychains, browsers' cookies) and
# Windows's AppData stay out. Hidden files deeper down (a project's .gitignore) are fine.
PRIVATE = (".*", "Library", "AppData", "Application Data", "Local Settings", "NTUSER*", "ntuser*")
SKIP = {".git", "node_modules", "target", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".tox", ".cache"}
WINDOWS = os.name == "nt"
# On Windows, names that open something other than a file of that name: devices (CON, NUL.txt: reading CON waits for
# the console; spaces before the extension do not count: "con .txt" is CON too), and, refused separately, a ':' (an
# alternate data stream, notes.md:x, or a drive) and a trailing dot or space (stripped: ".env." opens .env). _listed
# would refuse most as unlisted names; refused by name first anyway.
DEVICE = re.compile(r"(?i)(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$) *(\..*)?")
HIDDEN_ATTRS = 0x2 | 0x4  # Windows's FILE_ATTRIBUTE_HIDDEN and _SYSTEM
TEXT_MAX = 4 * 1024 * 1024  # larger files are not opened as text
RAW_MAX = 40 * 1024 * 1024  # images, PDFs... sent whole to the browser
CHUNK_MAX = 16 * 1024 * 1024  # a part of a file, for the hub to stream one of any size
LIST_MAX = 5000
WALK_MAX = 200_000
HISTORY_KEEP = 50
TRASH_DAYS = 30  # what is deleted from the site stays this long in base's trash on the computer
UPLOAD_MAX = 10 * 1024 * 1024  # a file sent from the site (base64 in a request of at most 16 MB)


def glob(pattern: str) -> re.Pattern:
    """A path pattern as a regular expression: '*' and '?' stay within a folder, '**/' crosses any number of them;
    case-insensitive. 'out/*.png' is out/a.png; 'out/**/*.png' is any PNG under out."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z", re.I)


class FsError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _parts(rel: str) -> list[str]:
    parts = [p for p in (rel or "").replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts:
        raise FsError("forbidden", "'..' is not allowed")
    if WINDOWS and any(":" in p or p[-1] in ". " or DEVICE.fullmatch(p) for p in parts):
        raise FsError("forbidden", "a name Windows takes for something else")
    return parts


def _listed(base: Path, parts: list[str]) -> list[str]:
    """The components as their folders list them. A name a folder does not list is another name for something:
    Windows's 8.3 short names (SSH~1 for .ssh, CLOUDF~1 for .cloudflared), which realpath keeps as they are seen
    through WSL, would slip past the checks on names; it is refused. Only the last component may be missing (a file
    about to be created)."""
    out, d = [], base
    for i, p in enumerate(parts):
        try:
            names = os.listdir(d)
        except OSError:
            raise FsError("not_found", "no such folder") from None
        if p in names:
            name = p
        else:
            same = [n for n in names if n.lower() == p.lower()]
            if same:
                name = same[0]
            elif os.path.lexists(d / p):
                raise FsError("forbidden", "not a name this folder lists")
            elif i == len(parts) - 1:
                name = p
            else:
                raise FsError("not_found", "no such file or folder")
        out.append(name)
        d = d / name
    return out


def _hidden_attr(e: os.DirEntry) -> bool:
    """Marked hidden or system by Windows (AppData, NTUSER.DAT, desktop.ini, the old 'Application Data' junctions):
    listed only with the hidden files, as dotfiles are. Display only: what is private is decided by name."""
    try:
        return bool(e.stat(follow_symlinks=False).st_file_attributes & HIDDEN_ATTRS)
    except (AttributeError, OSError):  # no such attributes outside Windows
        return False


def is_text(data: bytes) -> bool:
    if b"\x00" in data[:8192]:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


class Files:
    """allow opens private places again (their whole content), by pattern: ["Library", ".config"], or ["**"] for
    all. The credentials (DENY) stay closed unless secrets is true: whoever holds your key or one of your logged-in
    devices would get them too."""

    def __init__(self, roots: dict[str, str], deny=(), writable: bool = True, history: Path | None = None,
                 private=(), allow=(), secrets: bool = False, trash: Path | None = None):
        self.roots = {name: Path(os.path.realpath(os.path.expanduser(str(p)))) for name, p in roots.items()}
        self.deny = tuple(p.lower() for p in (*(() if secrets else DENY), *deny))
        self.writable = writable
        self.history = history
        self.trash = trash
        self.private = {name: [glob(p) for p in (*PRIVATE, *private)] for name in self.roots}
        self.allow = [glob(p) for p in allow]
        # Where tools keep their tokens, when not hidden (~/config on some computers): XDG_CONFIG_HOME, and base's own
        # configuration folder (node.toml holds this computer's token) with, when it is named base, the folder holding
        # it, which is where XDG_CONFIG_HOME pointed when it was found. A service started without the login's
        # XDG_CONFIG_HOME (launchd) opened ~/config: base's folder keeps it closed even then.
        conf = config_dir()
        places = [conf, conf.parent] if conf.name == "base" else [conf]
        if os.environ.get("XDG_CONFIG_HOME"):
            places.append(Path(os.environ["XDG_CONFIG_HOME"]))
        for place in places:
            real = Path(os.path.realpath(os.path.expanduser(str(place))))
            for name, base in self.roots.items():
                if base in real.parents:
                    self.private[name].append(glob(real.relative_to(base).as_posix()))

    def denied(self, name: str) -> bool:
        n = name.lower()
        return any(fnmatch.fnmatchcase(n, p) for p in self.deny)

    def hidden(self, root: str, parts: list[str] | tuple[str, ...]) -> bool:
        """Whether a path (its parts, relative to a root) is, or lies in, a private place."""
        pats = self.private.get(root, ())
        prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
        if not any(p.match(x) for x in prefixes for p in pats):
            return False
        return not any(a.match(x) for x in prefixes for a in self.allow)

    def resolve(self, root: str, rel: str) -> Path:
        base = self.roots.get(root)
        if base is None:
            raise FsError("not_found", f"no shared folder named {root!r}")
        parts = _parts(rel)
        if any(self.denied(p) for p in parts) or self.hidden(root, parts):
            raise FsError("forbidden", "private path")
        parts = _listed(base, parts)
        if any(self.denied(p) for p in parts) or self.hidden(root, parts):
            raise FsError("forbidden", "private path")
        real = Path(os.path.realpath(base.joinpath(*parts)))
        if real != base and base not in real.parents:
            raise FsError("forbidden", "outside the shared folder")
        inner = _listed(base, list(real.relative_to(base).parts))
        if any(self.denied(p) for p in inner) or self.hidden(root, inner):
            raise FsError("forbidden", "private path")
        return real

    def locate(self, path: str) -> tuple[str, str] | None:
        """The (root, relative path) of an absolute path, in the deepest root holding it; None outside every root."""
        real = Path(os.path.realpath(os.path.expanduser(path)))
        found = None
        for name, base in self.roots.items():
            if real == base or base in real.parents:
                if found is None or len(base.parts) > len(self.roots[found[0]].parts):
                    rel = real.relative_to(base).as_posix()
                    found = (name, "" if rel == "." else rel)
        return found

    def info(self) -> list[dict]:
        return [{"name": n, "path": str(p), "exists": p.is_dir()} for n, p in self.roots.items()]

    def list(self, root: str, path: str = "", hidden: bool = False) -> dict:
        d = self.resolve(root, path)
        if not d.is_dir():
            raise FsError("not_dir", "not a folder")
        inner = d.relative_to(self.roots[root]).parts
        entries = []
        with os.scandir(d) as it:
            for e in it:
                if self.denied(e.name) or (not hidden and (e.name.startswith(".") or _hidden_attr(e))) \
                        or self.hidden(root, (*inner, e.name)):
                    continue
                try:
                    st = e.stat(follow_symlinks=True)
                    kind = "dir" if stat.S_ISDIR(st.st_mode) else "file"
                    entries.append({"name": e.name, "kind": kind, "size": st.st_size if kind == "file" else None,
                                    "mtime": st.st_mtime, "link": e.is_symlink()})
                except OSError:
                    entries.append({"name": e.name, "kind": "broken", "size": None, "mtime": None, "link": True})
                if len(entries) >= LIST_MAX:
                    break
        entries.sort(key=lambda x: (x["kind"] != "dir", x["name"].lower()))
        return {"root": root, "path": "/".join(_parts(path)), "entries": entries,
                "truncated": len(entries) >= LIST_MAX, "writable": self.writable}

    def read(self, root: str, path: str) -> dict:
        p = self.resolve(root, path)
        if p.is_dir():
            raise FsError("is_dir", "this is a folder")
        if not p.exists():
            raise FsError("not_found", "no such file")
        st = p.stat()
        info = {"root": root, "path": "/".join(_parts(path)), "name": p.name, "size": st.st_size, "mtime": st.st_mtime,
                "mtime_ns": str(st.st_mtime_ns), "mime": mimetypes.guess_type(p.name)[0] or "",
                "writable": self.writable and os.access(p, os.W_OK)}
        if st.st_size > TEXT_MAX:
            return info | {"kind": "big"}
        data = p.read_bytes()
        if is_text(data):
            return info | {"kind": "text", "text": data.decode("utf-8")}
        return info | {"kind": "binary"}

    def raw(self, root: str, path: str, offset: int | None = None, length: int | None = None) -> dict:
        """The file whole (up to RAW_MAX), or with offset the length bytes from there (up to CHUNK_MAX; 0: only what
        it is), through the same checks each time: a part is asked for by its path like the whole."""
        p = self.resolve(root, path)
        if not p.is_file():
            raise FsError("not_found", "no such file")
        st = p.stat()
        info = {"name": p.name, "mime": mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                "size": st.st_size, "mtime": st.st_mtime}
        if offset is None:
            if st.st_size > RAW_MAX:
                raise FsError("too_big", f"larger than {RAW_MAX // 2**20} MB")
            return info | {"data": base64.b64encode(p.read_bytes()).decode()}
        offset, length = int(offset), int(CHUNK_MAX if length is None else length)
        if offset < 0 or not 0 <= length <= CHUNK_MAX:
            raise FsError("bad_request", f"a part is at most {CHUNK_MAX // 2**20} MB, from a position in the file")
        with open(p, "rb") as f:
            f.seek(offset)
            data = f.read(length) if length else b""
        return info | {"offset": offset, "data": base64.b64encode(data).decode()}

    def write(self, root: str, path: str, text: str, base: str | None) -> dict:
        """Save text; base is the mtime_ns the browser read (None for a new file)."""
        if not self.writable:
            raise FsError("read_only", "this computer shares its files read-only")
        p = self.resolve(root, path)
        if p.is_dir():
            raise FsError("is_dir", "this is a folder")
        if p.exists():
            st = p.stat()
            if base is None or str(st.st_mtime_ns) != str(base):
                raise FsError("conflict", "the file changed since it was opened")
            self._keep(p)
            mode = stat.S_IMODE(st.st_mode)
        else:
            if base is not None:
                raise FsError("conflict", "the file was deleted since it was opened")
            if not p.parent.is_dir():
                raise FsError("not_found", "no such folder")
            mode = 0o644
        tmp = p.with_name(f".{p.name}.base-{os.getpid()}-{time.time_ns()}")
        try:
            with open(tmp, "wb") as f:
                f.write(text.encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, mode)
            os.replace(tmp, p)
        finally:
            tmp.unlink(missing_ok=True)
        st = p.stat()
        return {"mtime_ns": str(st.st_mtime_ns), "mtime": st.st_mtime, "size": st.st_size}

    def _entry(self, root: str, path: str) -> Path:
        """A name in its folder, as the folder lists it, and that name itself: a link stays the link, never what it
        points to (only its folder is resolved, with every check). What a rename, a move or a delete acts on, as in a
        file manager: through resolve, renaming ~/projects/decoder, a link to pipeline_old, renamed pipeline_old
        itself. Never a shared folder itself."""
        parts = _parts(path)
        if not parts:
            raise FsError("forbidden", "not the shared folder itself")
        folder = self.resolve(root, "/".join(parts[:-1]))
        if not folder.is_dir():
            raise FsError("not_found", "no such folder")
        name = _listed(folder, parts[-1:])[0]
        inner = [*folder.relative_to(self.roots[root]).parts, name]
        if self.denied(parts[-1]) or self.denied(name) or self.hidden(root, [*parts[:-1], name]) \
                or self.hidden(root, inner):
            raise FsError("forbidden", "private path")
        return folder / name

    def _changing(self, root: str, path: str) -> Path:
        """A file, folder or link about to be renamed, moved or deleted (see _entry)."""
        if not self.writable:
            raise FsError("read_only", "this computer shares its files read-only")
        p = self._entry(root, path)
        if not os.path.lexists(p):
            raise FsError("not_found", "no such file or folder")
        return p

    def mkdir(self, root: str, path: str) -> dict:
        """A new folder, in a folder that exists."""
        if not self.writable:
            raise FsError("read_only", "this computer shares its files read-only")
        p = self.resolve(root, path)
        if p.exists():
            raise FsError("exists", "something with that name is already there")
        if not p.parent.is_dir():
            raise FsError("not_found", "no such folder")
        p.mkdir()
        return {"path": "/".join(_parts(path))}

    def move(self, root: str, path: str, to: str) -> dict:
        """Renamed, or moved elsewhere in the same shared folder, through the same checks on both names; never over
        something already there, never a folder into itself. A link moves itself, as a link (see _entry)."""
        src = self._changing(root, path)
        dst = self._entry(root, to)
        if dst == src:  # the same name but its case (_listed gives the name its folder lists)
            dst = src.with_name(_parts(to)[-1])
            if dst.name == src.name:
                return {"path": "/".join(_parts(path))}
            os.rename(src, dst)
            return {"path": "/".join(_parts(to))}
        if os.path.lexists(dst):  # a dangling link too
            raise FsError("exists", "something with that name is already there")
        if src.is_dir() and not src.is_symlink() and src in dst.parents:
            raise FsError("bad_request", "a folder cannot go into itself")
        shutil.move(str(src), str(dst))  # a rename on the same disk; across disks, copied then removed
        return {"path": "/".join(_parts(to))}

    def delete(self, root: str, path: str) -> dict:
        """Into base's trash on this computer, never erased at once: what is deleted from the site can be put back
        for a month (the trash's own folder says where each thing came from). A link goes itself, never what it
        points to (see _entry)."""
        p = self._changing(root, path)
        if self.trash is None:
            raise FsError("failed", "this computer has no trash folder for base")
        d = self.trash / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        d.mkdir(parents=True)
        (d / "from.txt").write_text(str(p) + "\n", encoding="utf-8")
        shutil.move(str(p), str(d / p.name))
        cut = time.time() - TRASH_DAYS * 86400
        for old in self.trash.iterdir():
            try:
                if old.is_dir() and old.stat().st_mtime < cut:
                    shutil.rmtree(old)
            except OSError:
                pass
        return {"trash": str(d / p.name)}

    def upload(self, root: str, path: str, data: str, replace: bool = False) -> dict:
        """A file sent from the site (a phone's photo, a document): a new one, or replacing one (whose old content is
        kept, as a save keeps it)."""
        if not self.writable:
            raise FsError("read_only", "this computer shares its files read-only")
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError:
            raise FsError("bad_request", "not base64") from None
        if len(raw) > UPLOAD_MAX:
            raise FsError("too_big", f"larger than {UPLOAD_MAX // 2**20} MB")
        p = self.resolve(root, path)
        if p.is_dir():
            raise FsError("is_dir", "a folder has that name")
        if p.exists():
            if not replace:
                raise FsError("exists", "a file with that name is already there")
            self._keep(p)
        elif not p.parent.is_dir():
            raise FsError("not_found", "no such folder")
        tmp = p.with_name(f".{p.name}.base-{os.getpid()}-{time.time_ns()}")
        try:
            with open(tmp, "wb") as f:
                f.write(raw)
            os.replace(tmp, p)
        finally:
            tmp.unlink(missing_ok=True)
        return {"path": "/".join(_parts(path)), "size": len(raw)}

    def _keep(self, p: Path) -> None:
        """A copy of what a save replaces, in the state folder (the 50 last per file)."""
        if self.history is None:
            return
        d = self.history / hashlib.sha1(str(p).encode()).hexdigest()[:16]
        d.mkdir(parents=True, exist_ok=True)
        (d / "path.txt").write_text(str(p) + "\n", encoding="utf-8")
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 1_000_000_000:09d}"
        shutil.copy2(p, d / f"{stamp}--{p.name}")
        kept = sorted(x for x in d.iterdir() if x.name != "path.txt")
        for old in kept[:-HISTORY_KEEP]:
            old.unlink(missing_ok=True)

    def latest(self, root: str, path: str, patterns: list[str], limit: int = 24) -> list[dict]:
        """The newest files under a folder whose path (relative to it) matches one of the patterns (see glob)."""
        top = self.resolve(root, path)
        if not top.is_dir():
            return []
        pats = [glob(p) for p in patterns]
        best: list[tuple[float, str, int]] = []
        seen = 0
        base = self.roots[root]
        for dirpath, dirnames, filenames in os.walk(top):
            inner = Path(dirpath).relative_to(base).parts
            dirnames[:] = [d for d in dirnames if d not in SKIP and not d.startswith(".") and not self.denied(d)
                           and not self.hidden(root, (*inner, d))]
            for fn in filenames:
                seen += 1
                if seen > WALK_MAX:
                    break
                if fn.startswith(".") or self.denied(fn):
                    continue
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, top).replace(os.sep, "/")
                if not any(p.match(rel) for p in pats):
                    continue
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                item = (st.st_mtime, rel, st.st_size)
                if len(best) < limit:
                    heapq.heappush(best, item)
                else:
                    heapq.heappushpop(best, item)
            if seen > WALK_MAX:
                break
        prefix = "/".join(_parts(path))
        out = []
        for mtime, rel, size in sorted(best, reverse=True):
            out.append({"root": root, "path": f"{prefix}/{rel}" if prefix else rel, "name": rel.rsplit("/", 1)[-1],
                        "rel": rel, "mtime": mtime, "size": size, "mime": mimetypes.guess_type(rel)[0] or ""})
        return out
