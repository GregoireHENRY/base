import base64

import pytest

from base.node.client import Node, image_kind
from base.node.files import FsError

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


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
