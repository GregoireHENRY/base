import os

import pytest

from base.node import files as files_module
from base.node.files import Files, FsError


def link_dir(target, link):
    """A link to a folder: a symlink, or on Windows without the right to make one, a junction (which anyone may)."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "projects"
    (root / "sim" / "out").mkdir(parents=True)
    # newline="\n": files.read gives the bytes as they are, and Windows would write \r\n
    (root / "sim" / "notes.md").write_text("# notes\n", newline="\n")
    (root / "sim" / "out" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (root / "sim" / ".env").write_text("SECRET=1\n")
    (root / "sim" / "id_ed25519").write_text("key\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("no\n")
    link_dir(outside, root / "escape")
    return Files({"projects": str(root)}, history=tmp_path / "history"), tmp_path


def test_list_hides_private_and_dotfiles(tree):
    files, _ = tree
    names = [e["name"] for e in files.list("projects", "sim")["entries"]]
    assert names == ["out", "notes.md"]
    names = [e["name"] for e in files.list("projects", "sim", hidden=True)["entries"]]
    assert ".env" not in names and "id_ed25519" not in names


@pytest.mark.parametrize("path", ["../outside/secret.txt", "sim/../../outside/secret.txt", "escape/secret.txt",
                                  "sim/.env", "sim/id_ed25519"])
def test_no_way_out(tree, path):
    files, _ = tree
    with pytest.raises(FsError):
        files.read("projects", path)


def test_whole_home_shared(tmp_path, monkeypatch):
    home = tmp_path / "home"
    for d in ("projects/x/.github", "Library/Mail", ".config/gh", "config/gh", "AppData/Local", "Documents"):
        (home / d).mkdir(parents=True)
    (home / "projects" / "x" / ".gitignore").write_text("out\n", newline="\n")
    (home / ".config" / "gh" / "hosts.yml").write_text("token\n")
    (home / "config" / "gh" / "hosts.yml").write_text("token\n")
    (home / ".zsh_history").write_text("secret\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    files = Files({"home": str(home)})
    names = [e["name"] for e in files.list("home", "", hidden=True)["entries"]]
    assert names == ["Documents", "projects"]
    for path in (".config/gh/hosts.yml", "config/gh/hosts.yml", ".zsh_history", "Library/Mail", "AppData/Local"):
        with pytest.raises(FsError):
            files.read("home", path)
    assert files.read("home", "projects/x/.gitignore")["text"] == "out\n"
    assert [e["name"] for e in files.list("home", "projects/x", hidden=True)["entries"]] == [".github", ".gitignore"]


def test_bases_own_config_folder_stays_private_without_xdg(tmp_path, monkeypatch):
    """A service started without the login's XDG_CONFIG_HOME (launchd on a Mac) opened ~/config:
    base's own configuration folder (node.toml holds the token) and, when it is named base, the folder holding it stay
    private even then."""
    home = tmp_path / "home"
    for d in ("config/base", "config/gh", "settings/mine", "settings/other", "projects"):
        (home / d).mkdir(parents=True)
    (home / "config" / "base" / "node.toml").write_text("token\n")
    (home / "config" / "gh" / "hosts.yml").write_text("token\n")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("BASE_CONFIG_DIR", str(home / "config" / "base"))
    files = Files({"home": str(home)})
    assert [e["name"] for e in files.list("home", "")["entries"]] == ["projects", "settings"]
    for path in ("config/base/node.toml", "config/gh/hosts.yml"):
        with pytest.raises(FsError):
            files.read("home", path)
    monkeypatch.setenv("BASE_CONFIG_DIR", str(home / "settings" / "mine"))  # not named base: only that folder
    files = Files({"home": str(home)})
    assert [e["name"] for e in files.list("home", "settings")["entries"]] == ["other"]


def test_node_toml_stays_closed_when_its_folder_is_opened(tmp_path, monkeypatch):
    """A computer opening its dot folders (allow = [".*"]), ~/.config among them: base's other files there show, its
    node.toml (the node's token) stays closed, as credentials do, unless secrets is true."""
    home = tmp_path / "home"
    (home / ".config" / "base").mkdir(parents=True)
    for name in ("node.toml", "hub.toml", "projects.toml"):
        (home / ".config" / "base" / name).write_text("x = 1\n", newline="\n")
    monkeypatch.setenv("BASE_CONFIG_DIR", str(home / ".config" / "base"))
    files = Files({"home": str(home)}, allow=[".*"])
    assert [e["name"] for e in files.list("home", ".config/base", hidden=True)["entries"]] == ["hub.toml", "projects.toml"]
    assert files.read("home", ".config/base/hub.toml")["text"] == "x = 1\n"
    with pytest.raises(FsError):
        files.read("home", ".config/base/node.toml")
    every = Files({"home": str(home)}, allow=[".*"], secrets=True)
    assert every.read("home", ".config/base/node.toml")["text"] == "x = 1\n"


def test_adb_private_key_stays_closed_when_android_folder_is_opened(tmp_path):
    home = tmp_path / "home"
    (home / ".android").mkdir(parents=True)
    for name in ("adbkey", "adbkey.pub"):
        (home / ".android" / name).write_text("k\n", newline="\n")
    files = Files({"home": str(home)}, allow=[".*"])
    assert [e["name"] for e in files.list("home", ".android", hidden=True)["entries"]] == ["adbkey.pub"]
    with pytest.raises(FsError):
        files.read("home", ".android/adbkey")


def test_allow_opens_private_places(tmp_path):
    home = tmp_path / "home"
    (home / "Library" / "Mobile Documents").mkdir(parents=True)
    (home / ".config").mkdir()
    (home / ".config" / "app.toml").write_text("x = 1\n", newline="\n")
    (home / ".ssh").mkdir()
    (home / ".ssh" / "config").write_text("Host a\n", newline="\n")
    files = Files({"home": str(home)}, allow=[".config", "Library"])
    assert files.read("home", ".config/app.toml")["text"] == "x = 1\n"
    assert [e["name"] for e in files.list("home", "Library")["entries"]] == ["Mobile Documents"]
    with pytest.raises(FsError):
        files.read("home", ".ssh/config")  # still a credential
    every = Files({"home": str(home)}, allow=["**"], secrets=True)
    assert every.read("home", ".ssh/config")["text"] == "Host a\n"


def test_names_a_folder_does_not_list_are_refused(tree, monkeypatch):
    # Windows 8.3 short names seen through WSL (SSH~1 for .ssh) reach a file under a name its folder does not list,
    # and realpath keeps that name: a hard link the listing hides behaves the same (a symlink would not: realpath
    # follows it to .env, which the name checks already refuse)
    files, tmp = tree
    real_listdir = os.listdir
    alias = tmp / "projects" / "sim" / "ENV~1"
    if not alias.exists():  # on Windows with short names on, ENV~1 may already be .env's own: the real case
        os.link(tmp / "projects" / "sim" / ".env", alias)
    monkeypatch.setattr(os, "listdir", lambda d: [n for n in real_listdir(d) if n != "ENV~1"])
    with pytest.raises(FsError) as e:
        files.read("projects", "sim/ENV~1")
    assert e.value.code == "forbidden"
    assert files.read("projects", "SIM/NOTES.MD")["text"] == "# notes\n"  # case aside, listed names pass


@pytest.mark.parametrize("path", ["sim/notes.md:hidden", "sim/.env::$DATA", "C:/Windows/win.ini", "sim/CON",
                                  "sim/nul.txt", "sim/con .txt", "sim/com1", "sim/LPT9.log", "sim/.env.",
                                  "sim/notes.md ", "sim/..."])
def test_names_windows_takes_for_something_else(tree, monkeypatch, path):
    # a stream, a drive, a device, or a name Windows strips (".env." opens .env): refused by name, on Windows
    files, _ = tree
    monkeypatch.setattr(files_module, "WINDOWS", True)
    with pytest.raises(FsError) as e:
        files.read("projects", path)
    assert e.value.code == "forbidden"
    with pytest.raises(FsError):
        files.write("projects", path, "x", base=None)


@pytest.mark.skipif(os.name == "nt", reason="':' cannot be in a Windows name")
def test_names_windows_refuses_are_fine_elsewhere(tree, monkeypatch):
    files, _ = tree
    monkeypatch.setattr(files_module, "WINDOWS", False)
    with pytest.raises(FsError) as e:
        files.read("projects", "sim/run 10:00.log")
    assert e.value.code == "not_found"  # looked for, not refused: a legal name on macOS and Linux


@pytest.mark.skipif(os.name != "nt", reason="Windows file attributes")
def test_windows_hidden_files_listed_with_the_hidden_ones(tree):
    import ctypes

    files, tmp = tree
    p = tmp / "projects" / "sim" / "desktop.ini"
    p.write_text("[.ShellClassInfo]\n")
    assert ctypes.windll.kernel32.SetFileAttributesW(str(p), 0x2)  # FILE_ATTRIBUTE_HIDDEN
    assert "desktop.ini" not in [e["name"] for e in files.list("projects", "sim")["entries"]]
    assert "desktop.ini" in [e["name"] for e in files.list("projects", "sim", hidden=True)["entries"]]


def test_unknown_root(tree):
    files, _ = tree
    with pytest.raises(FsError):
        files.list("home", "")


def test_read_text_and_binary(tree):
    files, _ = tree
    r = files.read("projects", "sim/notes.md")
    assert r["kind"] == "text" and r["text"] == "# notes\n"
    assert files.read("projects", "sim/out/a.png")["kind"] == "binary"


def test_write_checks_the_version_and_keeps_a_copy(tree):
    files, tmp = tree
    r = files.read("projects", "sim/notes.md")
    with pytest.raises(FsError) as e:
        files.write("projects", "sim/notes.md", "x", base="123")
    assert e.value.code == "conflict"
    w = files.write("projects", "sim/notes.md", "# notes\nmore\n", base=r["mtime_ns"])
    assert (tmp / "projects" / "sim" / "notes.md").read_text() == "# notes\nmore\n"
    kept = [p for p in (tmp / "history").rglob("*--notes.md")]
    assert len(kept) == 1 and kept[0].read_text() == "# notes\n"
    with pytest.raises(FsError):
        files.write("projects", "sim/notes.md", "y", base=r["mtime_ns"])  # stale now
    files.write("projects", "sim/notes.md", "z", base=w["mtime_ns"])


def test_new_file_and_read_only(tree):
    files, tmp = tree
    files.write("projects", "sim/todo.md", "- a\n", base=None)
    assert (tmp / "projects" / "sim" / "todo.md").exists()
    with pytest.raises(FsError):
        files.write("projects", "sim/.env", "x", base=None)
    ro = Files({"projects": str(tmp / "projects")}, writable=False)
    with pytest.raises(FsError):
        ro.write("projects", "sim/todo.md", "x", base=None)


def test_latest_and_locate(tree):
    files, tmp = tree
    (tmp / "projects" / "sim" / "out" / "run").mkdir()
    (tmp / "projects" / "sim" / "out" / "run" / "b.PNG").write_bytes(b"x")
    found = files.latest("projects", "sim", ["out/*.png"])
    assert [f["path"] for f in found] == ["sim/out/a.png"]
    found = files.latest("projects", "sim", ["out/**/*.png"])
    assert sorted(f["path"] for f in found) == ["sim/out/a.png", "sim/out/run/b.PNG"]
    assert files.locate(str(tmp / "projects" / "sim")) == ("projects", "sim")
    assert files.locate(str(tmp / "outside")) is None
