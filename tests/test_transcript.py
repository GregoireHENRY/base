import json

import pytest

from base.node.transcript import Index


def line(**d):
    return json.dumps(d) + "\n"


def user(text, **extra):
    return line(type="user", timestamp="2026-11-18T10:00:00Z", message={"role": "user", "content": text}, **extra)


def assistant(*blocks, mid="m1"):
    return line(type="assistant", timestamp="2026-11-18T10:00:01Z", message={"id": mid, "role": "assistant",
                                                                             "content": list(blocks)})


def test_turns(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_text(
        line(type="custom-title", customTitle="work-sim")
        + user("<system-reminder>noise</system-reminder>Run the baseline case", origin={"kind": "human"})
        + assistant({"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "Starting."})
        + assistant({"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "cargo run", "description": "Run it"}}, mid="m2")
        + line(type="user", message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "boom"}]})
        + line(type="attachment", attachment={"type": "queued_command", "prompt": "also plot it", "origin": {"kind": "human"}})
        + assistant({"type": "tool_use", "id": "t2", "name": "AskUserQuestion", "input": {"questions": [{"question": "Which mesh?", "options": [{"label": "2k"}, {"label": "8k"}]}]}}, mid="m3")
        + line(type="user", message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t2", "content": "8k"}]})
        + assistant({"type": "text", "text": "Done: **8k** run finished."}, mid="m4")
        + user("meta stuff", isMeta=True)
        + user("<task-notification><summary>Agent finished</summary></task-notification>", origin={"kind": "task-notification"})
        + line(type="system", subtype="turn_duration", durationMs=1234)
        + user("<command-name>/model</command-name>\n<command-message>model</command-message>\n<command-args>opus</command-args>")
    )
    idx = Index(p)
    v = idx.view("full")
    assert v["title"] == "work-sim" and v["total"] == 2
    t = v["turns"][0]
    assert t["prompt"] == {"kind": "user", "text": "Run the baseline case", "images": 0}
    kinds = [i["t"] for i in t["items"]]
    assert kinds == ["text", "tool", "user", "ask", "text", "note"]
    assert t["items"][1] == {"t": "tool", "name": "Bash", "s": "Run it", "err": True, "id": "t1"}
    assert t["items"][3]["answer"] == "8k" and "Which mesh?  (2k / 8k)" in t["items"][3]["text"]
    assert t["final"] == "Done: **8k** run finished." and t["steps"] == 1 and t["ms"] == 1234
    assert v["turns"][1]["prompt"]["kind"] == "command" and v["turns"][1]["prompt"]["text"] == "/model opus"
    results = idx.view("results")["turns"][0]["items"]
    assert [i["t"] for i in results] == ["user", "ask"]


def test_incremental_and_partial_lines(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_text(user("first", origin={"kind": "human"}))
    idx = Index(p)
    assert idx.view()["total"] == 1
    with open(p, "a") as f:
        f.write(user("second", origin={"kind": "human"}) + '{"type": "user", "mess')  # a line still being written
    assert idx.view()["total"] == 2
    with open(p, "a") as f:
        f.write('age": {"content": "third"}, "origin": {"kind": "human"}}\n')
    assert [t["prompt"]["text"] for t in idx.view()["turns"]] == ["first", "second", "third"]


def test_a_step_unfolded_and_the_turn_still_running(tmp_path):
    """A step's input and output are read back from the file on demand; a turn not finished tells what it does last."""
    p = tmp_path / "s.jsonl"
    shot = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}
    p.write_text(
        user("Plot the run", origin={"kind": "human"})
        + assistant({"type": "text", "text": "Looking at the output first."})
        + assistant({"type": "tool_use", "id": "t1", "name": "Bash",
                     "input": {"command": "ls out\nwc -l out/*.csv", "description": "List the outputs"}}, mid="m2")
        + line(type="user", message={"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1",
             "content": [{"type": "text", "text": "a.csv\n<system-reminder>noise</system-reminder>"}, shot]}]})
        + assistant({"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": "out/a.csv"}}, mid="m3")
    )
    idx = Index(p)
    t = idx.view("results")["turns"][0]
    assert t["ms"] is None and t["steps"] == 2
    assert t["last"] == {"t": "tool", "name": "Read", "s": "out/a.csv"}
    done = idx.step("t1")
    assert done["name"] == "Bash" and done["done"] and not done["err"]
    assert done["input"] == [["command", "ls out\nwc -l out/*.csv"], ["description", "List the outputs"]]
    assert done["output"] == "a.csv" and done["images"] == ["data:image/png;base64,iVBORw0KGgo="]
    running = idx.step("t2")
    assert running == {"name": "Read", "input": [["file_path", "out/a.csv"]], "done": False, "err": False,
                       "output": "", "images": []}
    with pytest.raises(KeyError):
        idx.step("nope")


def test_a_message_from_another_session_after_a_turn_is_a_turn_of_its_own(tmp_path):
    """Its reply must not become the ended turn's answer: Answers showed that reply instead of the real answer."""
    p = tmp_path / "s.jsonl"
    p.write_text(
        user('<pasted_content id="a1">Add the viewers</pasted_content id="a1">', origin={"kind": "human"})
        + assistant({"type": "text", "text": "All of it is live."})
        + line(type="system", subtype="turn_duration", durationMs=900)
        + user('Another Claude session sent a message:\n<cross-session-message from="bridge:x" from-name="work-main">'
               "Keep /api out of caches</cross-session-message>", origin={"kind": "peer"}, isMeta=True, turnOrigin="peer")
        + assistant({"type": "text", "text": "Done: no-store on /api."}, mid="m2")
        + line(type="system", subtype="turn_duration", durationMs=300)
        + user("<task-notification><summary>Build finished</summary></task-notification>",
               origin={"kind": "task-notification"})
        + assistant({"type": "text", "text": "The build passed."}, mid="m3")
    )
    turns = Index(p).view("results")["turns"]
    assert [(t["prompt"]["kind"], t["final"]) for t in turns] == [
        ("user", "All of it is live."), ("peer", "Done: no-store on /api."), ("notification", "The build passed.")]
    assert turns[0]["prompt"]["text"] == "Add the viewers"  # the paste's tags gone
    assert turns[1]["prompt"]["from"] == "work-main" and turns[1]["prompt"]["text"] == "Keep /api out of caches"


def test_a_command_run_with_an_exclamation_mark(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_text(user("<bash-input>git status</bash-input>", origin={"kind": "human"})
                 + user("<bash-stdout>nothing to commit</bash-stdout><bash-stderr></bash-stderr>", origin={"kind": "human"}))
    t = Index(p).view("full")["turns"]
    assert len(t) == 1 and t[0]["prompt"] == {"kind": "command", "text": "! git status"}
    assert t[0]["items"] == [{"t": "note", "kind": "command", "text": "nothing to commit"}]


def test_what_the_agent_says_between_steps_is_shown_its_reasoning_is_not(tmp_path):
    """Claude Code keeps the agent's messages between steps as thinking shown as "updates" (the Claude app shows them
    as text); the agent's own reasoning is thinking too, without that mark, or without text."""
    p = tmp_path / "s.jsonl"
    p.write_text(
        user("Merge the steps", origin={"kind": "human"})
        + line(type="assistant", timestamp="2026-11-19T00:00:01Z", thinkingDisplay="updates",
               message={"id": "m1", "role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": "x"},
                                                                     {"type": "thinking", "thinking": "Merging per stretch now."}]})
        + assistant({"type": "thinking", "thinking": "private reasoning"}, mid="m2")
        + assistant({"type": "text", "text": "Done."}, mid="m3")
    )
    t = Index(p).view("full")["turns"][0]
    assert [i["text"] for i in t["items"] if i["t"] == "text"] == ["Merging per stretch now.", "Done."]  # no reasoning
    assert t["final"] == "Done."


def test_a_steps_images_are_counted_for_the_page(tmp_path):
    p = tmp_path / "s.jsonl"
    shot = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "/9j/4AAQ"}}
    p.write_text(
        user("Look at the page", origin={"kind": "human"})
        + assistant({"type": "tool_use", "id": "t1", "name": "mcp__browser__screenshot", "input": {"tab": 1}})
        + line(type="user", message={"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "captured"}, shot, shot]}]}))
    tool = Index(p).view("full")["turns"][0]["items"][0]
    assert tool["t"] == "tool" and tool["shots"] == 2
