import os
import sys
import threading

import pytest

from base import serve


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("BASE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("BASE_CONFIG_DIR", str(tmp_path / "config"))
    (tmp_path / "state" / "logs").mkdir(parents=True)
    return tmp_path / "state"


def test_a_run_logs_what_it_prints_and_how_it_ended(state):
    env = {**os.environ, "PYTHONUTF8": "1"}
    code = serve.run("node", [sys.executable, "-c", "print('héllo 火'); raise SystemExit(3)"], env)
    assert code == 3
    log = (state / "logs" / "node.log").read_text(encoding="utf-8")
    assert "starting node" in log and "héllo 火" in log and "node stopped (3)" in log


def test_a_service_that_stops_is_started_again(monkeypatch):
    stop, runs, waits = threading.Event(), [], []

    def run(what, cmd, env):
        runs.append(what)
        if len(runs) == 4:
            stop.set()
        return 1

    monkeypatch.setattr(serve, "run", run)
    monkeypatch.setattr(stop, "wait", waits.append)  # no real waiting
    serve.keep("node", ["x"], {}, stop)
    assert runs == ["node"] * 4
    assert waits == [5, 10, 20, 40]  # stopping at once again and again: later and later


def test_one_at_a_time(state):
    first = serve.single(state / "serve.lock")
    assert first is not None
    assert serve.single(state / "serve.lock") is None
    first.close()
    again = serve.single(state / "serve.lock")
    assert again is not None
    again.close()


def test_a_missing_configuration_is_said(state):
    with pytest.raises(SystemExit, match="hub.toml is missing"):
        serve.command("hub")
