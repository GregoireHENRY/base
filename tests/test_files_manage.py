"""Folders made, files renamed, moved, deleted (into the trash, never erased) and sent from the site, through the
same checks as a save: nothing outside a shared folder, nothing private, never over something already there."""
import base64
import os

import pytest
from test_files import link_dir  # a symlink, or on Windows a junction

from base.node.files import Files, FsError


@pytest.fixture
def files(tmp_path):
    share = tmp_path / "share"
    (share / "notes").mkdir(parents=True)
    (share / "notes" / "a.md").write_text("A")
    (share / "b.txt").write_text("B")
    (share / ".ssh").mkdir()
    (share / ".ssh" / "id_rsa").write_text("secret")
    return Files({"share": str(share)}, history=tmp_path / "history", trash=tmp_path / "trash"), share, tmp_path


def test_a_new_folder(files):
    f, share, _ = files
    assert f.mkdir("share", "notes/figures")["path"] == "notes/figures" and (share / "notes" / "figures").is_dir()
    with pytest.raises(FsError, match="already there"):
        f.mkdir("share", "notes")
    with pytest.raises(FsError):
        f.mkdir("share", "none/deeper")
    with pytest.raises(FsError):
        f.mkdir("share", ".ssh/new")  # a private place


def test_renamed_and_moved_never_over_anything(files):
    f, share, _ = files
    f.move("share", "b.txt", "c.txt")
    assert (share / "c.txt").read_text() == "B" and not (share / "b.txt").exists()
    f.move("share", "c.txt", "notes/c.txt")
    assert (share / "notes" / "c.txt").exists()
    with pytest.raises(FsError, match="already there"):
        f.move("share", "notes/c.txt", "notes/a.md")
    with pytest.raises(FsError, match="into itself"):
        f.move("share", "notes", "notes/inner")
    with pytest.raises(FsError):
        f.move("share", "notes/a.md", ".ssh/a.md")  # into a private place
    with pytest.raises(FsError):
        f.move("share", ".ssh/id_rsa", "key.txt")  # out of one
    with pytest.raises(FsError, match="shared folder itself"):
        f.move("share", "", "x")


def test_deleted_into_the_trash_with_where_it_was(files):
    f, share, tmp = files
    r = f.delete("share", "notes")
    assert not (share / "notes").exists()
    kept = tmp / "trash" / r["trash"].split("trash")[-1].strip("\\/")
    assert (kept / "a.md").read_text() == "A"
    assert (kept.parent / "from.txt").read_text().strip() == str(share / "notes")
    with pytest.raises(FsError, match="shared folder itself"):
        f.delete("share", "")
    with pytest.raises(FsError):
        f.delete("share", ".ssh/id_rsa")


def test_a_file_sent_from_the_site(files):
    f, share, tmp = files
    data = base64.b64encode(b"\xff\xd8photo").decode()
    assert f.upload("share", "notes/photo.jpg", data)["size"] == 7
    assert (share / "notes" / "photo.jpg").read_bytes() == b"\xff\xd8photo"
    with pytest.raises(FsError, match="already there"):
        f.upload("share", "notes/photo.jpg", data)
    f.upload("share", "notes/photo.jpg", base64.b64encode(b"new").decode(), replace=True)
    assert (share / "notes" / "photo.jpg").read_bytes() == b"new"
    assert any(p.name.endswith("photo.jpg") for p in (tmp / "history").rglob("*"))  # the old one kept
    with pytest.raises(FsError):
        f.upload("share", ".ssh/authorized_keys", data)


def test_read_only_computers_change_nothing(tmp_path):
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "x").write_text("x")
    f = Files({"s": str(tmp_path / "s")}, writable=False, trash=tmp_path / "trash")
    for call in (lambda: f.mkdir("s", "d"), lambda: f.move("s", "x", "y"), lambda: f.delete("s", "x"),
                 lambda: f.upload("s", "z", "eA==")):
        with pytest.raises(FsError, match="read-only"):
            call()


def test_secrets_stay_closed_wherever_they_are(tmp_path):
    """Whatever hidden places are opened (allow), these never show unless secrets = true: Claude's login, token files,
    browsers' saved passwords and cookies."""
    share = tmp_path / "home"
    names = [".credentials.json", ".emulator_console_auth_token", "github_token", "auth.json", ".npmrc", "key4.db",
             "logins.json", "Login Data", "Cookies", "cookies.sqlite", "putty.ppk"]
    for n in names:
        (share / ".tool").mkdir(parents=True, exist_ok=True)
        (share / ".tool" / n).write_text("secret")
    (share / ".tool" / "settings.json").write_text("{}")
    opened = Files({"home": str(share)}, allow=["**"])
    assert [e["name"] for e in opened.list("home", ".tool", hidden=True)["entries"]] == ["settings.json"]
    for n in names:
        with pytest.raises(FsError):
            opened.read("home", f".tool/{n}")
    everything = Files({"home": str(share)}, allow=["**"], secrets=True)
    assert len(everything.list("home", ".tool", hidden=True)["entries"]) == len(names) + 1


def test_a_new_case_is_a_rename(files):
    f, share, _ = files
    assert f.move("share", "b.txt", "B.txt")["path"] == "B.txt"
    assert [p.name for p in share.iterdir() if p.name.lower() == "b.txt"] == ["B.txt"]


def test_a_link_renamed_or_deleted_itself_never_what_it_points_to(tmp_path):
    """Where ~/projects/decoder is a link to pipeline_old, renaming or deleting it from the site
    renamed or deleted pipeline_old itself. A link goes as a link, as in a file manager."""
    share = tmp_path / "projects"
    (share / "pipeline_old").mkdir(parents=True)
    (share / "pipeline_old" / "main.py").write_text("x")
    link_dir(share / "pipeline_old", share / "decoder")
    f = Files({"projects": str(share)}, history=tmp_path / "history", trash=tmp_path / "trash")
    assert f.move("projects", "decoder", "dec")["path"] == "dec"
    assert not os.path.lexists(share / "decoder") and (share / "dec" / "main.py").exists()  # the link, renamed
    with pytest.raises(FsError, match="already there"):
        f.move("projects", "pipeline_old", "dec")
    kept = f.delete("projects", "dec")["trash"]
    assert os.path.lexists(kept) and not os.path.lexists(share / "dec")
    assert [p.name for p in share.iterdir()] == ["pipeline_old"]
    assert (share / "pipeline_old" / "main.py").read_text() == "x"


def test_a_link_to_a_file_out_of_the_share_or_broken_goes_alone(tmp_path):
    share = tmp_path / "projects"
    (share / "survey").mkdir(parents=True)
    (share / "survey" / "mesh.py").write_text("m")
    (share / "kv").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("k")
    try:
        os.symlink(os.path.join("..", "survey", "mesh.py"), share / "kv" / "mesh.py")
        os.symlink(outside / "keep.txt", share / "kv" / "out.txt")
        os.symlink("nowhere", share / "kv" / "broken")
    except OSError:
        pytest.skip("no right to make symlinks here (Windows)")
    f = Files({"projects": str(share)}, history=tmp_path / "history", trash=tmp_path / "trash")
    with pytest.raises(FsError, match="already there"):
        f.move("projects", "survey/mesh.py", "kv/broken")  # never over a link, even a broken one
    for name in ("mesh.py", "out.txt", "broken"):
        f.delete("projects", f"kv/{name}")
    assert list((share / "kv").iterdir()) == []
    assert (share / "survey" / "mesh.py").read_text() == "m" and (outside / "keep.txt").read_text() == "k"
