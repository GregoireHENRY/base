from base.node import client


async def test_a_node_not_sharing_refuses_its_files_and_git(tmp_path, monkeypatch):
    """The hub refuses them first; the node too, whatever asks (the phone a viewer only)."""
    monkeypatch.setenv("BASE_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "share").mkdir()
    (tmp_path / "share" / "a.txt").write_text("a\n")
    node = client.Node({"node": {"name": "phone", "hub": "ws://127.0.0.1:1/node"}, "roots": {"share": str(tmp_path / "share")}})
    sent = []

    async def send(ws, data):
        sent.append(data)

    node.send = send
    await node.answer(None, {"id": 1, "method": "fs.list", "params": {"root": "share"}})
    assert [e["name"] for e in sent[-1]["result"]["entries"]] == ["a.txt"]
    assert node.share(False) == {"sharing": False}
    for i, method in enumerate(("fs.list", "fs.read", "git.repos"), 2):
        await node.answer(None, {"id": i, "method": method, "params": {"root": "share"} if method != "git.repos" else {}})
        assert sent[-1]["error"]["code"] == "not_sharing"
    await node.answer(None, {"id": 9, "method": "ping", "params": {}})
    assert sent[-1]["result"]["node"] == "phone"  # the rest still answers
    assert node.share(True) == {"sharing": True}
    await node.answer(None, {"id": 10, "method": "fs.list", "params": {"root": "share"}})
    assert "result" in sent[-1]
