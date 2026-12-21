"""Scoring for the 20-command voice check (scripts/voice_check.py)."""
from blink.voice_check import COMMANDS, Command, latency_ms, score, summary, word_accuracy

OPEN = Command("open_app", "Blink, open Safari", "open Safari", ("open_app",))


def row(transcript="open Safari", tools=("open_app",), provider="claude_code", path="brain", stages=None):
    st = stages if stages is not None else [
        {"stage": "end_of_speech", "ms": 0}, {"stage": "wake", "ms": 400, "raw": "Blink, open Safari."},
        {"stage": "tool_call", "ms": 1200, "tool": tools[0] if tools else None},
        {"stage": "tool_result", "ms": 1300, "tool": tools[0] if tools else None, "ok": True},
        {"stage": "first_audio", "ms": 1500}, {"stage": "reply", "ms": 1600, "text": "Opening Safari."}]
    return {"source": "voice", "transcript": transcript, "tools": list(tools), "provider": provider,
            "path": path, "stages": st}


def test_there_are_twenty_commands_with_five_browser_ones():
    assert len(COMMANDS) == 20
    assert sum(c.browser for c in COMMANDS) == 5
    assert len({c.slug for c in COMMANDS}) == 20


def test_ok_turn():
    s = score(OPEN, row())
    assert s.ok and s.latency_ms == 1500 and not s.slow


def test_wake_missed_shows_what_whisper_heard():
    s = score(OPEN, None, ["link, open Safari"])
    assert s.result == "wake missed" and "link, open Safari" in s.detail


def test_bad_transcript():
    assert score(OPEN, row(transcript="oh pen sofa rely")).result == "bad transcript"


def test_small_transcript_differences_are_fine():
    assert word_accuracy("Open Safari.", "open Safari") == 1.0
    assert word_accuracy("open my b l i n k folder", "open my B_L_I_N_K folder") == 1.0
    assert score(OPEN, row(transcript="Open safari please")).ok


def test_no_tool_and_claimed():
    r = row(tools=(), stages=[{"stage": "claimed_without_tool", "ms": 900}, {"stage": "reply", "ms": 1000}])
    s = score(OPEN, r)
    assert s.result == "no tool" and "claimed" in s.detail


def test_wrong_tool():
    s = score(OPEN, row(tools=("find_and_open",)))
    assert s.result == "wrong tool" and "find_and_open" in s.detail


def test_optional_tool_answered_from_context_is_ok():
    t = next(c for c in COMMANDS if c.slug == "time")
    s = score(t, row(transcript="what time is it?", tools=(), stages=[{"stage": "reply", "ms": 900, "text": "3 PM"}]))
    assert s.ok


def test_fallback_is_reported():
    st = row()["stages"] + [{"stage": "notice", "ms": 300, "text": "Claude isn't responding, sir. Switching to Groq."}]
    assert score(OPEN, row(stages=st)).result == "fallback"


def test_slow_is_flagged_separately():
    st = [{"stage": "end_of_speech", "ms": 0}, {"stage": "tool_result", "ms": 100, "tool": "open_app", "ok": True},
          {"stage": "first_audio", "ms": 4200}]
    s = score(OPEN, row(stages=st))
    assert s.ok and s.slow and s.latency_ms == 4200


def test_no_and_stop_paths():
    no = next(c for c in COMMANDS if c.slug == "text_no")
    assert score(no, row(transcript="No.", tools=(), path="confirmation", stages=[])).ok
    bad = row(transcript="No.", tools=("send_text",), path="confirmation",
              stages=[{"stage": "tool_result", "ms": 10, "tool": "send_text"}])
    assert score(no, bad).result == "wrong path"
    stop = next(c for c in COMMANDS if c.slug == "stop")
    assert score(stop, row(transcript="stop", tools=(), path="kill", stages=[])).ok
    assert score(stop, row(transcript="stop", tools=(), path="brain", stages=[])).result == "wrong path"


def test_latency_without_end_marker_counts_from_start():
    assert latency_ms({"stages": [{"stage": "first_audio", "ms": 700}]}) == 700
    assert latency_ms({"stages": []}) is None


def test_summary():
    scores = [score(OPEN, row()), score(OPEN, None), score(OPEN, row(tools=("quit_app",)))]
    s = summary(scores)
    assert s["ok"] == 1 and s["total"] == 3 and s["failures"] == {"wake missed": 1, "wrong tool": 1}
    assert s["median_latency_ms"] == 1500


def test_percent_sign_matches_spoken_percent():
    assert word_accuracy("Set the volume to 30%.", "set the volume to 30 percent") == 1.0


def test_clip_saver_only_records_while_flag_exists(tmp_path):
    import numpy as np

    from blink.audio.clips import FLAG, ClipSaver
    saver = ClipSaver(tmp_path)
    audio = np.zeros(1600, dtype=np.int16)
    assert saver.save(audio, "wake", raw="hi", hit=False) is None
    assert not (tmp_path / "live").exists()
    (tmp_path / FLAG).touch()
    name = saver.save(audio, "wake", raw="Blink", hit=True)
    assert name and (tmp_path / name).exists()
    assert '"hit": true' in (tmp_path / "bursts.jsonl").read_text()
    assert ClipSaver(None).save(audio, "wake") is None


def test_log_tail_handles_non_ascii_and_partial_lines(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("vc_script", "scripts/voice_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    path = tmp_path / "turns.jsonl"
    path.write_text('{"a": "old"}\n')
    tail = mod.Tail(path)
    with open(path, "a") as f:
        f.write('{"reply": "It\u2019s 3 \u00b0C, sir \u2014 caf\u00e9"}\n{"partial": ')
    assert tail.new() == [{"reply": "It\u2019s 3 \u00b0C, sir \u2014 caf\u00e9"}]
    with open(path, "a") as f:
        f.write('1}\n')
    assert tail.new() == [{"partial": 1}]
    assert tail.new() == []
