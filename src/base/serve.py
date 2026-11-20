"""Keeps base's services running where neither systemd nor launchd does: on Windows.

    base serve [--config DIR] hub node tunnel      (any of them)

starts each without a window, starts it again 5 s after it stops (later and later, up to a minute, while it keeps
stopping at once), and appends what it prints to <state>/logs/<what>.log; its own notes go to serve.log.
deploy/install.ps1 runs it at every logon, through the repository's pythonw.exe so that it has no window either.

The services belong to it: on Windows they run in a job object that ends with it, so stopping `base serve` (or its
task) stops them too. One runs at a time: a second one finds the lock in the state folder taken and leaves."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from .config import config_dir, single, state_dir

log = logging.getLogger("base.serve")
WHAT = ("hub", "node", "tunnel")
LOG_MAX = 5 * 1024 * 1024  # a log larger than this when its service starts is kept as <what>.log.1
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: a console program started without a console window


def python() -> str:
    """This Python, but python.exe rather than pythonw.exe: a service run by pythonw has nowhere to print."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        return str(exe.with_name("python.exe"))
    return str(exe)


def command(what: str) -> list[str]:
    if what == "tunnel":
        cf = shutil.which("cloudflared")
        conf = Path.home() / ".cloudflared" / "base.yml"
        if not cf:
            raise SystemExit("base serve: cloudflared is not installed")
        if not conf.exists():
            raise SystemExit(f"base serve: {conf} is missing (see deploy/cloudflared-base.example.yml)")
        # the config named, never the default config.yml, which may be another tunnel's
        return [cf, "tunnel", "--no-autoupdate", "--config", str(conf), "run"]
    if not (config_dir() / f"{what}.toml").exists():
        raise SystemExit(f"base serve: {config_dir() / f'{what}.toml'} is missing (see config/{what}.example.toml)")
    return [python(), "-m", "base", what]


def rotated(path: Path) -> Path:
    try:
        if path.exists() and path.stat().st_size > LOG_MAX:
            path.replace(path.with_name(path.name + ".1"))
    except OSError:  # still open somewhere: next time
        pass
    return path


def run(what: str, cmd: list[str], env: dict) -> int | str:
    """One run of a service, until it stops; its exit code."""
    with open(rotated(state_dir() / "logs" / f"{what}.log"), "ab") as out:
        out.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} base serve: starting {what}\n".encode())
        out.flush()
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env,
                                    creationflags=NO_WINDOW if os.name == "nt" else 0)
            code = proc.wait()
        except OSError as e:
            code = f"not started: {e}"
        out.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} base serve: {what} stopped ({code})\n".encode())
    return code


def keep(what: str, cmd: list[str], env: dict, stop: threading.Event) -> None:
    delay = 5
    while not stop.is_set():
        started = time.time()
        try:
            code = run(what, cmd, env)
        except Exception as e:  # noqa: BLE001 - noted, and the service started again: nothing else would
            log.exception("%s: could not be run", what)
            code = f"failed: {e}"
        if time.time() - started > 60:
            delay = 5
        log.warning("%s stopped (%s), again in %s s", what, code, delay)
        stop.wait(delay)
        delay = min(delay * 2, 60)


def tie_to_me() -> None:
    """Windows: this process in a job object that kills everything in it when it closes, that is when this process
    ends however it ends; the services started from here join the job, so they never outlive it."""
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):  # JOBOBJECT_BASIC_LIMIT_INFORMATION
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    job = k32.CreateJobObjectW(None, None)  # never closed: the handle goes when this process does
    info = Extended()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (job and k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))  # 9: extended limits
            and k32.AssignProcessToJobObject(job, k32.GetCurrentProcess())):
        log.warning("no job object (error %s): the services may outlive base serve", ctypes.get_last_error())


def main(what: list[str], config: str | None = None) -> None:
    if config:
        os.environ["BASE_CONFIG_DIR"] = config
    logs = state_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    # a file, not the screen: under pythonw there is none
    logging.basicConfig(filename=logs / "serve.log", encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    what = list(dict.fromkeys(what))
    try:
        cmds = {w: command(w) for w in what}
    except SystemExit as e:
        log.error("%s", e)
        raise
    lock = single(state_dir() / "serve.lock")  # a second `base serve` would start the services twice
    if lock is None:
        log.info("another base serve is running: leaving")
        raise SystemExit("base serve: already running")
    if os.name == "nt":
        tie_to_me()
    # each service with the same configuration, in UTF-8 whatever Windows's code page
    env = {**os.environ, "BASE_CONFIG_DIR": str(config_dir()), "PYTHONUTF8": "1",
           # what is added here only, for a terminal's shell to leave out (base.node.terminal.shell_env)
           "BASE_ADDED": ",".join(k for k in ("PYTHONUTF8",) if k not in os.environ)}
    log.info("serving %s (configuration %s)", ", ".join(what), config_dir())
    stop = threading.Event()
    threads = [threading.Thread(target=keep, args=(w, cmds[w], env, stop), name=w, daemon=True) for w in what]
    for t in threads:
        t.start()
    try:
        while any(t.is_alive() for t in threads):
            time.sleep(3600)
    except KeyboardInterrupt:
        stop.set()
