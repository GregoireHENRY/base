"""Where base keeps its configuration and its state, and how it reads them.

Configuration: $BASE_CONFIG_DIR, else $XDG_CONFIG_HOME/base, else ~/.config/base. It holds hub.toml and projects.toml
on the computer running the hub, and node.toml on every computer with a node (examples in config/ of the repository).
State (the hub's database, the copies a save replaces, reports waiting for the hub): $BASE_STATE_DIR, else
$XDG_STATE_HOME/base, else ~/.local/state/base."""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

NODE_TEMPLATE = """\
[node]
name = "{name}"
hub = "{hub}"
token = "{token}"

# What this computer shares (name = folder). Hidden folders, Library (macOS), AppData (Windows) and the
# XDG_CONFIG_HOME folder stay private unless [files] allow names them; credentials need secrets = true too.
[roots]
home = "~"

[files]
writable = true
# allow = [".config", "Library"]     # open private places again (["**"]: all of them)
# secrets = false                    # true: SSH/GPG keys, .env files, tokens, keychains readable too
"""


def config_dir() -> Path:
    if os.environ.get("BASE_CONFIG_DIR"):
        return Path(os.environ["BASE_CONFIG_DIR"]).expanduser()
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config").expanduser() / "base"


def state_dir() -> Path:
    if os.environ.get("BASE_STATE_DIR"):
        return Path(os.environ["BASE_STATE_DIR"]).expanduser()
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state").expanduser() / "base"


def single(path: Path):
    """A lock held while this process lives (keep what it returns), or None while another process holds it: one `base
    serve` per computer, one node per name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def load(name: str, required: bool = False) -> dict:
    path = config_dir() / name
    if not path.exists():
        if required:
            example = name.replace(".toml", ".example.toml")
            raise SystemExit(f"base: {path} is missing (start from config/{example} in the repository)")
        return {}
    with open(path, "rb") as f:
        return tomllib.load(f)


def write_node(name: str, hub: str, token: str) -> Path:
    """Set [node] name, hub and token in node.toml (created if missing), keeping the rest; readable by its owner only."""
    path = config_dir() / "node.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    values = {"name": name, "hub": hub, "token": token}
    if not path.exists():
        text = NODE_TEMPLATE.format(**values)
    else:
        text = path.read_text(encoding="utf-8")  # utf-8 everywhere: Windows would read with its ANSI code page
        if not re.search(r"^\[node\]\s*$", text, re.M):
            text = "[node]\n" + "\n" + text
        for key, value in values.items():
            line = f'{key} = "{value}"'
            section = re.search(r"^\[node\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
            body = section.group(1)
            if re.search(rf"^{key}\s*=.*$", body, re.M):
                body = re.sub(rf"^{key}\s*=.*$", line.replace("\\", "\\\\"), body, count=1, flags=re.M)
            else:
                body = "\n" + line + body
            text = text[: section.start(1)] + body + text[section.end(1):]
    tomllib.loads(text)  # still valid
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)
    return path
