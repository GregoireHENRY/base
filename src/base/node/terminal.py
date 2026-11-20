"""Terminals: a shell on this computer, opened from Files in the folder shown, to unzip a file and see its folder
appear, or anything else done in a shell.

Off unless node.toml says [terminal] enabled = true, and never on a computer sharing its files read-only: a shell
runs as you, with everything you can do, past every check Files makes (private places, credentials), so whoever
holds your key or one of your logged-in devices can do it too.

Each terminal is a shell in a pseudo-terminal (ConPTY on Windows, a pty elsewhere), so that it is a terminal to what
runs in it: colours, line editing, Ctrl+C, full-screen programs. It outlives the page: a page attaches to it, gets
what it printed lately (the last BUFFER characters, or only what the page lacks), then what it prints, pushed to the
hub as it comes while some page watches. It ends when its shell exits, when base ends it, when the node stops, or
after IDLE with no page attached and nothing printed."""

from __future__ import annotations

import codecs
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

from .files import Files, FsError

log = logging.getLogger("base.node")
WINDOWS = os.name == "nt"
BUFFER = 200_000  # characters kept of what a terminal printed, for a page attaching (or coming back) to it
MAX_OPEN = 8  # terminals running at once on a computer
IDLE = 24 * 3600  # a terminal no page has watched and that printed nothing for this long is ended
KEEP_ENDED = 600  # an ended terminal is still listed this long, for a page to see how it ended
READ = 65536


def default_shell() -> list[str]:
    """PowerShell 7, else Windows PowerShell, else cmd on Windows; elsewhere the login shell (as Terminal starts it)."""
    if WINDOWS:
        for name in ("pwsh", "powershell"):
            found = shutil.which(name)
            if found:
                return [found, "-NoLogo"]
        return [os.environ.get("COMSPEC") or "cmd.exe"]
    shell = None
    try:
        import pwd

        shell = pwd.getpwuid(os.getuid()).pw_shell
    except (ImportError, KeyError, OSError):
        pass
    shell = shell or os.environ.get("SHELL") or "/bin/sh"
    return [shell, "-l"]


def shell_env() -> dict[str, str]:
    """The node's environment, less what is base's own: its BASE_ variables (the state folder of a test node...) and
    what `base serve` added for its services (PYTHONUTF8 on Windows), so that the shell is yours as you know it."""
    env = dict(os.environ)
    for name in (env.get("BASE_ADDED") or "").split(","):
        env.pop(name.strip(), None)
    for name in [k for k in env if k.upper().startswith("BASE_") or k.upper() == "VIRTUAL_ENV"]:
        env.pop(name)
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    if sys.platform == "darwin" and not env.get("LANG"):
        env["LANG"] = "en_US.UTF-8"  # as Terminal sets it: launchd gives none, and zsh would then print UTF-8 as bytes
    return env


# Windows: ConPTY, through ctypes (no package to install)

if WINDOWS:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _COORD(ctypes.Structure):
        _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

    class _STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                    ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                    ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                    ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                    ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

    class _STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", _STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class _PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE), ("dwProcessId", wintypes.DWORD),
                    ("dwThreadId", wintypes.DWORD)]

    _k32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p,
                                wintypes.DWORD]
    _k32.CreatePipe.restype = wintypes.BOOL
    _k32.CreatePseudoConsole.argtypes = [_COORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.HANDLE)]
    _k32.CreatePseudoConsole.restype = ctypes.c_long  # an HRESULT
    _k32.ResizePseudoConsole.argtypes = [wintypes.HANDLE, _COORD]
    _k32.ResizePseudoConsole.restype = ctypes.c_long
    _k32.ClosePseudoConsole.argtypes = [wintypes.HANDLE]
    _k32.ClosePseudoConsole.restype = None
    _k32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                                       ctypes.POINTER(ctypes.c_size_t)]
    _k32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    _k32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                               ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    _k32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    _k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    _k32.DeleteProcThreadAttributeList.restype = None
    _k32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
                                    wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p,
                                    ctypes.POINTER(_PROCESS_INFORMATION)]
    _k32.CreateProcessW.restype = wintypes.BOOL
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.TerminateProcess.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL

    _PSEUDOCONSOLE = 0x00020016  # PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE
    _EXTENDED_STARTUPINFO_PRESENT = 0x00080000
    _CREATE_UNICODE_ENVIRONMENT = 0x00000400
    _STARTF_USESTDHANDLES = 0x00000100
    _INFINITE = 0xFFFFFFFF


class WinPty:
    """A program in a pseudoconsole: what it prints comes as the VT sequences of a terminal, what is written to it
    arrives as typed. Its console is never a window (conhost runs headless behind ConPTY)."""

    def __init__(self, argv: list[str], cwd: str, env: dict, cols: int, rows: int):
        def check(ok, what):
            if not ok:
                raise OSError(f"{what}: {ctypes.FormatError(ctypes.get_last_error())}")

        in_r, in_w, out_r, out_w = (wintypes.HANDLE() for _ in range(4))
        check(_k32.CreatePipe(ctypes.byref(in_r), ctypes.byref(in_w), None, 0), "CreatePipe")
        check(_k32.CreatePipe(ctypes.byref(out_r), ctypes.byref(out_w), None, 0), "CreatePipe")
        self.hpc = wintypes.HANDLE()
        hr = _k32.CreatePseudoConsole(_COORD(cols, rows), in_r, out_w, 0, ctypes.byref(self.hpc))
        # the pseudoconsole keeps its own copies of its ends: ours closed, or the output would never end
        _k32.CloseHandle(in_r)
        _k32.CloseHandle(out_w)
        if hr != 0:
            _k32.CloseHandle(in_w)
            _k32.CloseHandle(out_r)
            raise OSError(f"CreatePseudoConsole failed ({hr & 0xFFFFFFFF:#x}): Windows 10 1809 or later is needed")
        size = ctypes.c_size_t()
        _k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))  # asks the size it needs
        attrs = ctypes.create_string_buffer(size.value)
        pi = _PROCESS_INFORMATION()
        try:
            check(_k32.InitializeProcThreadAttributeList(attrs, 1, 0, ctypes.byref(size)), "InitializeProcThreadAttributeList")
            try:
                # the value is the pseudoconsole's handle itself, not a pointer to it
                check(_k32.UpdateProcThreadAttribute(attrs, 0, _PSEUDOCONSOLE, self.hpc, ctypes.sizeof(self.hpc),
                                                     None, None), "UpdateProcThreadAttribute")
                si = _STARTUPINFOEXW()
                si.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
                # its standard handles left empty, for the pseudoconsole's: else it would take the node's, which
                # write to node.log (base serve), and print nothing in the terminal
                si.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
                si.lpAttributeList = ctypes.cast(attrs, ctypes.c_void_p)
                cmd = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
                block = ctypes.create_unicode_buffer(
                    "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0")
                check(_k32.CreateProcessW(None, cmd, None, None, False,
                                          _EXTENDED_STARTUPINFO_PRESENT | _CREATE_UNICODE_ENVIRONMENT,
                                          block, cwd, ctypes.byref(si), ctypes.byref(pi)), "CreateProcess")
            finally:
                _k32.DeleteProcThreadAttributeList(attrs)
        except OSError:
            _k32.ClosePseudoConsole(self.hpc)
            _k32.CloseHandle(in_w)
            _k32.CloseHandle(out_r)
            raise
        _k32.CloseHandle(pi.hThread)
        self.proc, self.pid = pi.hProcess, pi.dwProcessId
        self.rfd = msvcrt.open_osfhandle(out_r.value, os.O_RDONLY | os.O_BINARY)
        self.wfd = msvcrt.open_osfhandle(in_w.value, os.O_WRONLY | os.O_BINARY)
        self.lock = threading.Lock()
        self.code: int | None = None
        # the pseudoconsole closed when the shell exits: what was printed is flushed, then the output ends. The only
        # thread that waits on the process and reads its exit code: its handle is closed once this one is done
        self.waiter = threading.Thread(target=self._wait, name=f"term-wait-{self.pid}", daemon=True)
        self.waiter.start()

    def _wait(self) -> None:
        _k32.WaitForSingleObject(self.proc, _INFINITE)
        code = wintypes.DWORD()
        _k32.GetExitCodeProcess(self.proc, ctypes.byref(code))
        self.code = code.value
        self._close_console()

    def _close_console(self) -> None:
        with self.lock:
            hpc, self.hpc = self.hpc, None
        if hpc:
            _k32.ClosePseudoConsole(hpc)  # ends what else still runs in it

    def read(self) -> bytes:
        try:
            return os.read(self.rfd, READ)
        except OSError:  # the pipe broken: the pseudoconsole closed
            return b""

    def write(self, data: bytes) -> None:
        os.write(self.wfd, data)

    def resize(self, cols: int, rows: int) -> None:
        with self.lock:
            if self.hpc:
                _k32.ResizePseudoConsole(self.hpc, _COORD(cols, rows))

    def kill(self) -> None:
        _k32.TerminateProcess(self.proc, 1)
        self._close_console()

    def wait(self) -> int | None:
        self.waiter.join()
        return self.code

    def done(self) -> None:
        for fd in (self.rfd, self.wfd):
            try:
                os.close(fd)
            except OSError:
                pass
        _k32.CloseHandle(self.proc)


# a session leader's controlling terminal, then the shell: run by a short Python step rather than by preexec_fn,
# which is unsafe in a process full of threads (the node's)
_CTTY = ("import fcntl, os, sys, termios\n"
         "try:\n"  # TIOCSCTTY's value where a Python lacks the name (macOS's _IO('t', 97), Linux's)
         "    fcntl.ioctl(0, getattr(termios, 'TIOCSCTTY', 0x20007461 if sys.platform == 'darwin' else 0x540E), 0)\n"
         "except OSError:\n"  # the shell all the same, without job control
         "    pass\n"
         "os.execvp(sys.argv[1], sys.argv[1:])")


class PosixPty:
    """A program on a pty, in a session of its own whose controlling terminal it is (Ctrl+C, job control)."""

    def __init__(self, argv: list[str], cwd: str, env: dict, cols: int, rows: int):
        import fcntl
        import struct
        import termios

        self._fcntl, self._struct, self._termios = fcntl, struct, termios
        master, slave = os.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            self.proc = subprocess.Popen([sys.executable, "-I", "-S", "-c", _CTTY, *argv], stdin=slave, stdout=slave,
                                         stderr=slave, cwd=cwd, env=env, start_new_session=True, close_fds=True)
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)
        self.fd, self.pid = master, self.proc.pid

    def read(self) -> bytes:
        try:
            return os.read(self.fd, READ)
        except OSError:  # EIO: no program has the pty open any more
            return b""

    def write(self, data: bytes) -> None:
        while data:
            data = data[os.write(self.fd, data):]

    def resize(self, cols: int, rows: int) -> None:
        try:
            self._fcntl.ioctl(self.fd, self._termios.TIOCSWINSZ, self._struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def kill(self) -> None:
        import signal

        for sig, wait in ((signal.SIGHUP, 2.0), (signal.SIGKILL, 0)):
            try:
                os.killpg(self.pid, sig)  # the session's whole group, as closing a terminal window does
            except OSError:
                return
            try:
                self.proc.wait(wait)
                return
            except subprocess.TimeoutExpired:
                continue

    def wait(self) -> int | None:
        return self.proc.wait()

    def done(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass


Pty = WinPty if WINDOWS else PosixPty


class Term:
    def __init__(self, tid: str, root: str, path: str, cwd: str, argv: list[str], cols: int, rows: int, emit,
                 watch: bool):
        self.id, self.root, self.path, self.cwd = tid, root, path, cwd
        self.shell = Path(argv[0]).stem
        self.started = self.last = time.time()
        self.lock = threading.Lock()
        self.chunks: deque[str] = deque()  # what it printed lately, its first character at self.start
        self.size = 0
        self.start = 0
        self.clean = True  # what was dropped ended a line: what is kept starts one
        self.watchers = 1 if watch else 0
        self.code: int | None = None
        self.ended: float | None = None
        self.emit = emit  # sends a push to the hub (the Terminals' current one)
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.pty = Pty(argv, cwd, shell_env(), cols, rows)
        self.typed: queue.Queue[bytes | None] = queue.Queue()
        threading.Thread(target=self._read, name=f"term-read-{tid}", daemon=True).start()
        threading.Thread(target=self._write, name=f"term-write-{tid}", daemon=True).start()

    def _read(self) -> None:
        while True:
            data = self.pty.read()
            if not data:
                break
            self._out(self.decoder.decode(data))
        self._out(self.decoder.decode(b"", final=True))
        code = self.pty.wait()
        with self.lock:
            self.code, self.ended = code, time.time()
            watched = self.watchers > 0
        self.typed.put(None)
        self.pty.done()
        log.info("terminal %s ended (%s)", self.id, code)
        if watched:
            self.emit({"id": self.id, "end": code})

    def _out(self, text: str) -> None:
        if not text:
            return
        with self.lock:
            at = self.start + self.size
            self.chunks.append(text)
            self.size += len(text)
            while self.size - len(self.chunks[0]) >= BUFFER:
                first = self.chunks.popleft()
                self.size -= len(first)
                self.start += len(first)
                self.clean = first.endswith("\n")
            self.last = time.time()
            watched = self.watchers > 0
        if watched:  # waits until it is sent: a page reading slowly slows the shell, never the node's memory
            self.emit({"id": self.id, "at": at, "out": text})

    def _write(self) -> None:
        while True:
            data = self.typed.get()
            if data is None:
                return
            try:
                self.pty.write(data)
            except OSError:
                return

    def since(self, since: int | None) -> dict:
        """What the page lacks: from since if this still holds it, else all it holds (reset: the page starts over),
        from the start of a line when the beginning was dropped."""
        with self.lock:
            text = "".join(self.chunks)
            self.chunks = deque([text] if text else [])
            total = self.start + len(text)
            if since is not None and self.start <= since <= total:
                return {"text": text[since - self.start:], "to": total, "reset": False}
            cut = 0 if self.clean else text.find("\n", 0, 4096) + 1
            return {"text": text[cut:], "to": total, "reset": True}

    def info(self) -> dict:
        return {"id": self.id, "root": self.root, "path": self.path, "cwd": self.cwd, "shell": self.shell,
                "started": self.started, "watched": self.watchers > 0, "ended": self.ended, "code": self.code}


class Terminals:
    def __init__(self, cfg: dict, files: Files):
        t = cfg.get("terminal") or {}
        # never on a computer sharing its files read-only: its shell could write anything
        self.enabled = bool(t.get("enabled")) and files.writable
        shell = t.get("shell")
        self.argv = ([shell] if isinstance(shell, str) else list(shell)) if shell else None
        self.files = files
        self.terms: dict[str, Term] = {}
        self.lock = threading.Lock()
        self.sink = None  # while connected to the hub: sends a push, waiting until it is sent

    def emit(self, data: dict) -> None:
        sink = self.sink
        if sink is not None:
            try:
                sink(data)
            except Exception as e:  # noqa: BLE001 - the hub gone or slow: the page catches up when it attaches again
                log.info("a terminal's output not sent: %s", e)

    def get(self, tid: str) -> Term:
        t = self.terms.get(str(tid))
        if t is None:
            raise FsError("not_found", "no such terminal: it ended, or its computer restarted")
        return t

    def open(self, id: str, root: str, path: str = "", cols: int = 80, rows: int = 24,  # noqa: A002 - the hub's name
             watch: bool = False) -> dict:
        if not self.enabled:
            raise FsError("terminal_off", "the terminal is off on this computer: [terminal] enabled = true in its "
                                          "node.toml turns it on")
        tid = str(id)
        if not tid or len(tid) > 64 or tid in self.terms:
            raise FsError("bad_request", "a new terminal needs a new id")
        cwd = self.files.resolve(root, path)
        if not cwd.is_dir():
            raise FsError("not_dir", "not a folder")
        with self.lock:
            running = [t for t in self.terms.values() if t.code is None]
            if len(running) >= MAX_OPEN:
                raise FsError("too_many", f"{MAX_OPEN} terminals already run on this computer: end one first")
            t = Term(tid, root, "/".join(p for p in path.replace("\\", "/").split("/") if p), str(cwd),
                     self.argv or default_shell(), _size(cols, 80), _size(rows, 24), self.emit, watch)
            self.terms[tid] = t
        log.info("terminal %s opened in %s (%s)", tid, cwd, t.shell)
        return t.info() | t.since(0)

    def attach(self, id: str, since: int | None = None) -> dict:  # noqa: A002
        t = self.get(id)
        with t.lock:
            t.watchers += 1
        return t.info() | t.since(None if since is None else int(since))

    def detach(self, id: str) -> None:  # noqa: A002
        t = self.terms.get(str(id))
        if t is not None:
            with t.lock:
                t.watchers = max(0, t.watchers - 1)
                t.last = max(t.last, time.time())

    def input(self, id: str, data: str) -> None:  # noqa: A002
        t = self.terms.get(str(id))
        if t is not None and t.code is None:
            t.typed.put(str(data).encode("utf-8", "replace"))

    def resize(self, id: str, cols: int, rows: int) -> None:  # noqa: A002
        t = self.terms.get(str(id))
        if t is not None and t.code is None:
            t.pty.resize(_size(cols, 80), _size(rows, 24))

    def close(self, id: str) -> dict:  # noqa: A002
        t = self.get(id)
        if t.code is None:
            t.pty.kill()
        return {"id": t.id}

    def unwatch_all(self) -> None:
        """The hub gone: no page watches any more (each attaches again when the hub is back)."""
        for t in list(self.terms.values()):
            with t.lock:
                t.watchers = 0

    def list(self) -> list[dict]:
        return [t.info() for t in sorted(self.terms.values(), key=lambda t: t.started)]

    def sweep(self) -> None:
        now = time.time()
        for t in list(self.terms.values()):
            if t.code is None and t.watchers == 0 and now - t.last > IDLE:
                log.info("terminal %s ended: nobody watched it and it printed nothing for a day", t.id)
                t.pty.kill()
            elif t.ended and t.watchers == 0 and now - t.ended > KEEP_ENDED:
                self.terms.pop(t.id, None)


def _size(v, default: int) -> int:
    try:
        return max(2, min(1000, int(v)))
    except (TypeError, ValueError):
        return default
