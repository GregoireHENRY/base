import base64
import os
import time

import pytest

from base.node import client
from base.node.client import Node, attach_name, image_kind
from base.node.files import FsError

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def test_a_file_s_name_as_kept_for_a_session():
    """Its own name (the agent sees what it is), nothing in it a path in a message breaks on, nothing outside its folder."""
    names = {"Présentation finale.pdf": "Presentation_finale.pdf", "C:\\Users\\alex\\report (v2).PDF": "report_v2.PDF",
             "../../etc/passwd": "passwd", "..": "file", "": "file", "é": "e", "报告.pdf": "file.pdf",
             "CON.txt": "file_CON.txt", "nul": "file_nul", "archive.tar.gz": "archive.tar.gz", ".env": "file.env",
             "a" * 300 + ".pdf": "a" * 116 + ".pdf", "ab." * 50 + "md": "ab." * 38 + "ab.md"}  # cut after a dot
    for given, kept in names.items():
        assert attach_name(given) == kept, given
        assert attach_name(kept) == kept, kept  # the pieces after the first name the file by it


def test_a_file_for_a_message_comes_in_pieces_and_keeps_its_name(tmp_path, monkeypatch):
    """A PDF in a reply, not only images. Pieces, as a request to the hub is at most 16 MB."""
    monkeypatch.setenv("BASE_STATE_DIR", str(tmp_path / "state"))
    node = Node({"node": {"name": "t", "hub": "ws://127.0.0.1:1/node"}, "roots": {"t": str(tmp_path)}})
    pdf = b"%PDF-1.7\n" + bytes(range(256)) * 40
    first, rest = pdf[:5000], pdf[5000:]
    part = node.attach("Rapport été.pdf", b64(first), offset=0, last=False)["part"]
    with pytest.raises(FsError):  # a piece missing: refused, not a file with a hole
        node.attach("Rapport été.pdf", b64(rest), offset=6000, last=True, part=part)
    path = node.attach("Rapport été.pdf", b64(rest), offset=len(first), last=True, part=part)["path"]
    assert path.endswith("Rapport_ete.pdf") and open(path, "rb").read() == pdf
    assert os.path.dirname(os.path.dirname(path)) == str(tmp_path / "state" / "attachments")
    sub = part.split("/")[0]
    for bad in ("../../x", f"{sub}/..", f"{sub}/../../x.pdf", "20990101-000000-zzzzzz/a.pdf", "20990101-000000-abcdef/a.pdf"):
        with pytest.raises(FsError):  # only a file on its way, in the attachments' folder
            node.attach("x", b64(b"x"), offset=1, last=True, part=bad)
    with pytest.raises(FsError):
        node.attach("x.pdf", "not base64 at all!")
    # a month later, its folder goes when the next file comes
    old = time.time() - 40 * 86400
    os.utime(os.path.dirname(path), (old, old))
    node.attach("empty.txt", "")
    assert not os.path.exists(path)
    monkeypatch.setattr(client, "ATTACH_MAX", 10)
    part = node.attach("big.bin", b64(b"x" * 8), offset=0, last=False)["part"]
    with pytest.raises(FsError) as e:
        node.attach("big.bin", b64(b"x" * 8), offset=8, last=True, part=part)
    assert e.value.code == "too_big" and not (tmp_path / "state" / "attachments" / part.split("/")[0]).exists()


def test_image_kind_from_the_bytes():
    assert image_kind(PNG) == "png"
    assert image_kind(b"\xff\xd8\xff\xe0" + b"\0" * 8) == "jpg"
    assert image_kind(b"RIFF\0\0\0\0WEBPVP8 ") == "webp"
    assert image_kind(b"<svg onload=alert(1)>") is None


def test_an_image_for_a_reply_is_kept_where_sessions_open_it(tmp_path, monkeypatch):
    monkeypatch.setenv("BASE_STATE_DIR", str(tmp_path / "state"))
    node = Node({"node": {"name": "t", "hub": "ws://127.0.0.1:1/node"}, "roots": {"t": str(tmp_path)}})
    path = node.image(base64.b64encode(PNG).decode())["path"]
    assert path.endswith(".png") and open(path, "rb").read() == PNG
    assert str(tmp_path / "state" / "images") in path
    with pytest.raises(FsError):
        node.image(base64.b64encode(b"#!/bin/sh\nrm -rf ~\n").decode())
    with pytest.raises(FsError):
        node.image("not base64 at all!")


def test_the_plans_limits_as_usage_shows_them():
    """The usage service's answer (its newer shape): the week, Fable's week by its scope, unknown keys ignored."""
    from base.node.plan import windows

    answer = {"five_hour": None, "seven_day": {"utilization": 45.0, "resets_at": "2026-11-21T07:59:59+00:00"},
              "limits": [{"kind": "weekly_all", "group": "weekly", "percent": 45, "severity": "normal",
                          "resets_at": "2026-11-21T07:59:59+00:00", "scope": None},
                         {"kind": "weekly_scoped", "group": "weekly", "percent": 70, "severity": "normal",
                          "resets_at": "2026-11-21T07:59:59+00:00",
                          "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None}}],
              "tangelo": None}
    w = windows(answer)
    assert [(x["label"], x["percent"]) for x in w] == [("week", 45), ("Fable", 70)]
    assert w[0]["resets_at"] == 1795247999  # 2026-11-21 07:59:59 UTC, as seconds
    assert windows({"seven_day": {"utilization": 12, "resets_at": None}}) == [
        {"label": "week", "percent": 12, "resets_at": None, "severity": "normal"}]  # the older shape
