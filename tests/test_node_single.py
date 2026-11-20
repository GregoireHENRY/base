"""One node per name on a computer: a second one waits for the first to stop. Two connected under one name take the
connection from each other every few seconds (on the phone, an update left the old node beside the new one)."""

import threading
import time

from base.config import single
from base.node import client


def test_a_second_node_under_one_name_waits_for_the_first(tmp_path, monkeypatch):
    monkeypatch.setenv("BASE_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(client, "LOCK_WAIT", 0.05)
    started = threading.Event()

    class Node:
        def __init__(self, cfg):
            pass

        async def run(self):
            started.set()

    monkeypatch.setattr(client, "Node", Node)
    first = single(tmp_path / "node-phone.lock")  # the node already running under that name
    assert first is not None
    second = threading.Thread(target=client.main, args=({"node": {"name": "phone"}},), daemon=True)
    second.start()
    time.sleep(0.4)
    assert not started.is_set()  # waits while the first runs
    first.close()
    second.join(5)
    assert started.is_set()  # and starts once it has stopped


def test_another_name_is_another_node(tmp_path):
    phone = single(tmp_path / "node-phone.lock")
    work = single(tmp_path / "node-work.lock")
    assert phone is not None and work is not None
    assert single(tmp_path / "node-phone.lock") is None
    phone.close()
    work.close()
