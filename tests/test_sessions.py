import itertools
import json

from base.node import sessions


def transcript(path, *entries):
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return path


def test_title_is_the_claude_apps(tmp_path):
    """The title the Claude app shows: the one given with /rename, else the latest one Claude Code made up."""
    made = transcript(tmp_path / "a.jsonl", {"type": "ai-title", "aiTitle": "First idea"},
                      {"type": "ai-title", "aiTitle": "Daily notes"})
    assert sessions.tail(made)["title"] == "Daily notes"
    named = transcript(tmp_path / "b.jsonl", {"type": "custom-title", "customTitle": "home-games"},
                       {"type": "ai-title", "aiTitle": "Weekly games night plan"})
    assert sessions.tail(named)["title"] == "home-games"


def reply(model, effort=None, text="Done."):
    return {"type": "assistant", "message": {"model": model, "content": [{"type": "text", "text": text}]},
            **({"effort": effort} if effort else {})}


def printed(out, kind="user"):
    """What a local command (/model, /effort) printed: the user's message in 2.1.32x, a system entry in 2.1.290."""
    text = f"<local-command-stdout>{out}</local-command-stdout>"
    if kind == "system":
        return {"type": "system", "subtype": "local_command", "content": text, "commandRun": {"command": "model", "args": ""}}
    return {"type": "user", "message": {"role": "user", "content": text}}


FABLE = reply("claude-fable-5-2", "medium")
LIMIT = reply("<synthetic>", text="You've hit your Fable limit · resets 9am (UTC). /model to switch models.")
TO_OPUS = printed("Set model to `Opus 5.5` and saved as your default for new sessions")
TO_MAX = printed("Set effort level to max (this session only): Maximum capability with deepest reasoning.")
_files = itertools.count()


def on(tmp_path, *entries):
    t = sessions.tail(transcript(tmp_path / f"s{next(_files)}.jsonl", *entries))  # one file each: tail() caches
    return t.get("model"), t.get("effort")


def test_what_a_session_is_on_is_its_last_reply_s(tmp_path):
    """Without a status line (some computers have none), its last reply says the model and effort; a limit hit, shown as a
    reply made by no model, says nothing."""
    assert on(tmp_path, FABLE) == ("claude-fable-5-2", "medium")
    assert on(tmp_path, FABLE, LIMIT) == ("claude-fable-5-2", "medium")


def test_a_switch_shows_before_the_next_reply(tmp_path):
    """A session hit its Fable limit and was switched to Opus at max from base, and base kept saying
    Fable: it read only the last reply. What /model and /effort printed counts, the newest first."""
    assert on(tmp_path, FABLE, LIMIT, TO_OPUS, TO_MAX) == ("Opus 5.5", "max")
    assert on(tmp_path, FABLE, LIMIT, TO_OPUS, TO_MAX, reply("claude-opus-5-5", "max")) == ("claude-opus-5-5", "max")
    # the effort said before a switch of model was the other model's: not known, unless the switch says it
    assert on(tmp_path, FABLE, TO_MAX, TO_OPUS) == ("Opus 5.5", None)
    with_it = printed("Set model to `Opus 5.5` and saved as your default for new sessions · `max` effort for this session only")
    assert on(tmp_path, FABLE, with_it) == ("Opus 5.5", "max")
    older = printed("Set model to `Opus 5.5` and saved as your default for new sessions with `high` effort")
    assert on(tmp_path, FABLE, older) == ("Opus 5.5", "high")
    assert on(tmp_path, FABLE, printed("Kept model as `Opus 5.5`", "system")) == ("Opus 5.5", None)
    # only what the command printed: not a tool's output quoting it
    quoted = {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "content": "<local-command-stdout>Set model to `Sonnet 5.5`</local-command-stdout>"}]}}
    assert on(tmp_path, FABLE, quoted) == ("claude-fable-5-2", "medium")


def test_two_sessions_in_one_folder_find_their_panes(tmp_path, monkeypatch):
    """Their derived names (main-01, main-e0) are not their panes' titles, and the folder cannot tell them apart."""
    folder = str(tmp_path)
    paths = {"s1": transcript(tmp_path / "s1.jsonl", {"type": "ai-title", "aiTitle": "Daily notes"}),
             "s2": transcript(tmp_path / "s2.jsonl", {"type": "ai-title", "aiTitle": "Garden plan"})}
    monkeypatch.setattr(sessions, "registry", lambda: [
        {"id": sid, "name": name, "cwd": folder, "state": "idle"} for sid, name in (("s1", "main-01"), ("s2", "main-e0"))])
    monkeypatch.setattr(sessions, "transcript_path", lambda sid: paths.get(sid))
    monkeypatch.setattr(sessions, "herdr_agents", lambda: [
        {"pane_id": "wC:pJ", "agent": "claude", "agent_status": "done", "terminal_title_stripped": "Garden plan", "cwd": folder},
        {"pane_id": "wC:p1", "agent": "claude", "agent_status": "working", "terminal_title_stripped": "Daily notes",
         "cwd": folder}])
    live = sessions.live()
    assert [(s["name"], s["title"], s["pane"]) for s in live] == [("main-01", "Daily notes", "wC:p1"),
                                                                 ("main-e0", "Garden plan", "wC:pJ")]


def panes_of(monkeypatch, tmp_path, registry, panes):
    """sessions.live() over a made-up registry (id, name, folder, title) and herdr's panes (id, title, folder)."""
    paths = {sid: transcript(tmp_path / f"{sid}.jsonl", {"type": "ai-title", "aiTitle": title})
             for sid, _, _, title in registry if title}
    monkeypatch.setattr(sessions, "registry", lambda: [
        {"id": sid, "name": name, "cwd": cwd, "state": "idle"} for sid, name, cwd, _ in registry])
    monkeypatch.setattr(sessions, "transcript_path", lambda sid: paths.get(sid))
    monkeypatch.setattr(sessions, "herdr_agents", lambda: [
        {"pane_id": pid, "agent": "claude", "agent_status": "idle", "terminal_title_stripped": title, "cwd": cwd}
        for pid, title, cwd in panes])
    return {s["id"]: s["pane"] for s in sessions.live()}


def test_a_session_outside_herdr_never_takes_anothers_pane(tmp_path, monkeypatch):
    """A reply is typed into the pane: given to the wrong session, the user's words would go to another agent."""
    desk = ("desk", "", "/x", "Desktop chat")  # in the Claude app, not in herdr
    herd = ("herd", "work-main", "/x", "work-main")
    for registry in ([desk, herd], [herd, desk]):
        got = panes_of(monkeypatch, tmp_path, registry, [("w6:p1", "work-main", "/x")])
        assert got["desk"] is None and got["herd"] == "w6:p1"


def test_no_guess_when_the_pane_could_be_either_sessions(tmp_path, monkeypatch):
    # a resumed session keeps its title: two live sessions, one title, one folder, one pane
    for registry in ([("a", "", "/x", "Pipeline calibration"), ("b", "", "/x", "Pipeline calibration")],
                     [("a", "", "/x", None), ("b", "", "/x", None)]):  # or no title yet: the folder alone
        got = panes_of(monkeypatch, tmp_path, registry, [("w6:p1", "Pipeline calibration", "/x")])
        assert got["a"] is None and got["b"] is None
        assert got["pane-w6-p1"] == "w6:p1"  # the pane is still there, on its own, to answer


def test_the_pane_in_the_sessions_folder_first(tmp_path, monkeypatch):
    elsewhere = ("a", "", "/x", "Fix the build")  # same title, another folder, no pane
    owner = ("b", "", "/y", "Fix the build")
    for registry in ([elsewhere, owner], [owner, elsewhere]):
        got = panes_of(monkeypatch, tmp_path, registry, [("w6:p1", "Fix the build", "/y")])
        assert got["a"] is None and got["b"] == "w6:p1"


def test_by_title_or_by_folder_when_only_one_fits(tmp_path, monkeypatch):
    got = panes_of(monkeypatch, tmp_path, [("a", "", "/x", None), ("b", "", "/y", "Moved on")],
                   [("w6:p1", "Claude Code", "/x"), ("w6:p2", "Moved on", "/z")])
    assert got["a"] == "w6:p1"  # alone in its folder with one pane: no title needed
    assert got["b"] == "w6:p2"  # the one pane with its title, though herdr sees it in another folder


def fake_herdr(monkeypatch, screen="", stall=False, old=None, starts=True):
    """herdr, as prompt() uses it: each call kept; a prompt that stalls (no turn within 5 s), or a herdr too old for
    --wait; the screen's last lines; a turn that starts, or not, after one more Enter."""
    calls = []

    def herdr(*args, timeout=15, as_json=True):
        calls.append(args[:2] + tuple(a for a in args[2:] if a.startswith("--") or a in ("enter",)))
        if args[:2] == ("agent", "prompt") and "--wait" in args:
            if old:
                raise sessions.HerdrError("herdr", old)
            if stall:
                raise sessions.HerdrError("agent_prompt_stalled", "agent_prompt_stalled: no activity within 5000ms")
        if args[:2] == ("agent", "read"):
            return screen
        if args[:2] == ("agent", "wait") and not starts:
            raise sessions.HerdrError("herdr", "timeout")
        return {}

    monkeypatch.setattr(sessions, "herdr", herdr)
    return calls


BOX = "\n".join(["  Its last answer.", "✻ Baked for 9s · done 16:58", "─" * 30 + " work-pipeline ─", "{}", "─" * 40,
                 "  ⏵⏵ auto mode on · 1 monitor"])


def test_a_prompt_waits_for_the_turn_to_start(monkeypatch):
    calls = fake_herdr(monkeypatch)
    assert sessions.prompt("w6:pT", "hello") == {}
    assert calls == [("agent", "prompt", "--wait", "--until", "--until", "--timeout")]


def test_a_stalled_prompt_left_in_the_box_gets_one_enter(monkeypatch):
    """A message with two image paths sat in the session's input box, its Enter lost."""
    calls = fake_herdr(monkeypatch, screen=BOX.format("❯ [Pasted text #1 +3 lines]"), stall=True)
    assert sessions.prompt("w6:pT", "what should i reply?\n\n@/a.png\n@/b.png") == {
        "stalled": True, "pressed": True, "started": True}
    assert [c[:3] for c in calls] == [("agent", "prompt", "--wait"), ("agent", "read", "--source"),
                                      ("agent", "send-keys", "enter"), ("agent", "wait", "--until")]
    assert [c for c in calls if c[:2] == ("agent", "prompt")] == [calls[0]]  # never the text twice


def test_a_stalled_prompt_says_so_when_enter_does_not_start_it(monkeypatch):
    fake_herdr(monkeypatch, screen=BOX.format("❯ yes, go"), stall=True, starts=False)
    assert sessions.prompt("w6:pT", "yes, go") == {"stalled": True, "pressed": True, "started": False}


def test_a_stalled_prompt_not_in_the_box_gets_no_key(monkeypatch):
    """An empty box (it may have arrived after all), or one showing Claude Code's hint: nothing pressed."""
    for box in ("❯ ", '❯ Try "how does <filepath> work?"'):
        calls = fake_herdr(monkeypatch, screen=BOX.format(box), stall=True)
        assert sessions.prompt("w6:pT", "hello there") == {"stalled": True, "pressed": False, "started": False}
        assert not [c for c in calls if c[:2] == ("agent", "send-keys")]


def test_a_herdr_without_wait_prompts_as_before(monkeypatch):
    """It refuses the flag before typing anything: herdr 0.9.5's words for an unknown flag, or clap's."""
    for refusal in ("unknown option: --wait", "error: unexpected argument '--wait' found"):
        calls = fake_herdr(monkeypatch, old=refusal)
        assert sessions.prompt("w6:pT", "hello") == {}
        assert calls == [("agent", "prompt", "--wait", "--until", "--until", "--timeout"), ("agent", "prompt")]


def test_waiting_reads_the_input_box():
    assert sessions.waiting(BOX.format("❯ [Pasted text #2 +12 lines]"), "a\nb\nc")
    assert sessions.waiting(BOX.format("❯ > quoted line from it"), "> quoted line from it\n\nmy answer")
    assert not sessions.waiting(BOX.format("❯"), "hello")
    assert not sessions.waiting("> hello\n" + BOX.format("❯ "), "hello")  # its echo above the box is not the box
    assert not sessions.waiting("", "hello")
