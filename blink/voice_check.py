"""
The 20-command voice check: what to say, and how each turn is scored from turns.jsonl.

scripts/voice_check.py walks Chad through the list while the real BLINK runs; this module holds
the list and the scoring so they can be unit-tested.

Failure kinds, in the order they're checked (the first one that applies is the turn's result):
    wake missed     no turn started (the wake word wasn't heard)
    bad transcript  what whisper heard is too far from what was said
    fallback        the first-choice brain failed and another took over
    no tool         a tool was needed but none ran
    wrong tool      a different tool ran
    wrong path      "no" / "stop" didn't cancel
and separately:
    slow            more than SLOW_MS from end of speech to first audio
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

SLOW_MS = 2000
TRANSCRIPT_MIN_ACCURACY = 0.75


@dataclass(frozen=True)
class Command:
    slug: str
    say: str                      # exactly what to say, wake word included
    request: str                  # the part after the wake word (what the transcript should be)
    tools: tuple[str, ...] = ()   # any of these counts as right; empty = no tool needed
    tool_optional: bool = False   # e.g. time/weather can be answered from context
    path: str | None = None       # "confirmation" / "kill" for the no/stop commands
    note: str = ""
    browser: bool = False


COMMANDS: list[Command] = [
    Command("open_app", "Blink, open Safari", "open Safari", ("open_app",)),
    Command("open_folder", "Blink, open my WebsiteBuild folder", "open my WebsiteBuild folder", ("find_and_open",)),
    Command("time", "Hey Blink, what time is it?", "what time is it?", ("get_time",), tool_optional=True),
    Command("weather", "Blink, what's the weather tomorrow?", "what's the weather tomorrow?", ("get_weather",),
            tool_optional=True),
    Command("volume_set", "Blink, set the volume to 30 percent", "set the volume to 30 percent", ("set_volume",)),
    Command("volume_up", "Blink, make it louder", "make it louder", ("set_volume",)),
    Command("timer", "Blink, set a timer for five minutes", "set a timer for five minutes", ("set_timer",)),
    Command("text", "Blink, text Mom I'm running late", "text Mom I'm running late", ("send_text",),
            note="BLINK should read it back and ask. Don't answer yet: the next command is your answer."),
    Command("text_no", "No.", "No.", (), path="confirmation",
            note="Say it as soon as BLINK finishes asking, no wake word. If the orb has already gone idle, "
                 "say 'Blink, no'. Nothing should be sent."),
    Command("web_search", "Blink, search the web for the best pizza in Lakeland",
            "search the web for the best pizza in Lakeland", ("web_search",)),
    Command("two_breath", "Blink. (pause until it chimes or the orb changes) Open Spotify", "Open Spotify",
            ("open_app",), note="Say 'Blink', stop, then say 'Open Spotify' once it's listening."),
    Command("play", "Blink, play music", "play music", ("media_play_pause", "media_control")),
    Command("brightness", "Blink, dim the screen", "dim the screen", ("set_brightness",)),
    Command("open_spelled", "Blink, open my B_L_I_N_K folder", "open my B_L_I_N_K folder", ("find_and_open",),
            note="Say it the way you normally would (e.g. 'blink folder')."),
    Command("stop", "Blink, stop", "stop", (), path="kill"),
    Command("browser_open", "Blink, open apple.com", "open apple.com", ("open_url",), browser=True),
    Command("browser_scroll", "Blink, scroll down", "scroll down", ("scroll",), browser=True),
    Command("browser_click", "Blink, click Store", "click Store", ("click",), browser=True),
    Command("browser_read", "Blink, what's on this page?", "what's on this page?",
            ("read_page", "describe_page"), browser=True),
    Command("browser_back", "Blink, go back", "go back", ("go_back",), browser=True),
]


def words(text: str) -> list[str]:
    text = text.lower().replace("_", " ").replace("%", " percent")
    return re.findall(r"[a-z0-9']+", text)


def word_accuracy(heard: str, expected: str) -> float:
    """1.0 = identical words; uses edit-distance-style matching over words."""
    a, b = words(heard), words(expected)
    if not a and not b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


@dataclass
class Score:
    command: Command
    result: str                       # "ok" or a failure kind
    detail: str = ""
    latency_ms: int | None = None
    slow: bool = False
    transcript: str = ""
    provider: str | None = None
    tools: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.result == "ok"


def stage(row: dict[str, Any], name: str) -> dict[str, Any] | None:
    return next((s for s in row.get("stages", []) if s.get("stage") == name), None)


def latency_ms(row: dict[str, Any]) -> int | None:
    """End of speech -> first audio, in ms."""
    end, first = stage(row, "end_of_speech"), stage(row, "first_audio")
    if not first:
        return None
    return first["ms"] - (end["ms"] if end else 0)


def score(cmd: Command, row: dict[str, Any] | None, overheard: list[str] | None = None) -> Score:
    if row is None:
        heard = "; ".join(repr(t) for t in (overheard or [])[-3:])
        return Score(cmd, "wake missed", f"whisper heard {heard}" if heard else "no speech reached whisper")
    transcript = row.get("transcript", "") or ""
    tools = list(row.get("tools") or [])
    lat = latency_ms(row)
    base = dict(latency_ms=lat, slow=lat is not None and lat > SLOW_MS, transcript=transcript,
                provider=row.get("provider"), tools=tools)

    acc = word_accuracy(transcript, cmd.request)
    if acc < TRANSCRIPT_MIN_ACCURACY:
        return Score(cmd, "bad transcript", f"heard {transcript!r} ({acc:.0%})", **base)

    notices = [s.get("text", "") for s in row.get("stages", []) if s.get("stage") == "notice"]
    switched = [n for n in notices if "Switching to" in n]
    if switched:
        return Score(cmd, "fallback", switched[0], **base)

    if cmd.path:
        if row.get("path") != cmd.path:
            return Score(cmd, "wrong path", f"expected {cmd.path}, got {row.get('path')}", **base)
        ran = [s for s in row.get("stages", []) if s.get("stage") == "tool_result"]
        if ran:
            return Score(cmd, "wrong path", f"a tool ran: {ran[0].get('tool')}", **base)
        return Score(cmd, "ok", **base)

    if cmd.tools:
        if not tools:
            if cmd.tool_optional and (row.get("reply") or stage(row, "reply")):
                return Score(cmd, "ok", "answered from context", **base)
            claimed = stage(row, "claimed_without_tool")
            return Score(cmd, "no tool", "claimed it was done without a tool" if claimed else "", **base)
        if not any(t in cmd.tools for t in tools):
            return Score(cmd, "wrong tool", f"ran {', '.join(tools)}; wanted {' or '.join(cmd.tools)}", **base)
    return Score(cmd, "ok", **base)


def summary(scores: list[Score]) -> dict[str, Any]:
    by_kind: dict[str, int] = {}
    for s in scores:
        if not s.ok:
            by_kind[s.result] = by_kind.get(s.result, 0) + 1
    lats = [s.latency_ms for s in scores if s.latency_ms is not None]
    return {
        "total": len(scores),
        "ok": sum(s.ok for s in scores),
        "success_rate": round(sum(s.ok for s in scores) / len(scores), 3) if scores else 0.0,
        "median_latency_ms": round(statistics.median(lats)) if lats else None,
        "slow": sum(s.slow for s in scores),
        "failures": dict(sorted(by_kind.items(), key=lambda kv: -kv[1])),
    }


# ----------------------------------------------------------------- clip regression (wake + STT on Chad's voice)
async def evaluate_clips(folder, stt=None, wake=None) -> dict[str, Any]:
    """
    Re-run the wake matcher and speech recognition on the labelled clips in <folder>/labels.json.

    wake_rate      share of wake clips where "Blink" was detected
    word_accuracy  mean word accuracy of the request text (wake clips said in one breath + request clips)
    """
    import json
    import wave
    from pathlib import Path

    import numpy as np

    from blink.audio.stt import WhisperCppSTT
    from blink.audio.wakeword import WhisperWakeWord

    folder = Path(folder)
    labels = json.loads((folder / "labels.json").read_text())
    stt = stt or WhisperCppSTT()
    wake = wake or WhisperWakeWord()
    await stt.start()
    per_clip, wake_hits, wake_total, accs = [], 0, 0, []
    try:
        for lab in labels:
            path = folder / lab["file"]
            if not path.exists():
                continue
            with wave.open(str(path)) as w:
                audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
            if lab["wake"]:
                raw = await stt.transcribe(wake.pad(audio), prompt=wake.prompt, track=False)
                hit, request = wake.match(raw)
                wake_total += 1
                wake_hits += hit
                heard = request if hit else raw
            else:
                raw = heard = await stt.transcribe(audio, track=False)
                hit = None
            acc = word_accuracy(heard, lab["expected_request"]) if lab["expected_request"] else None
            if acc is not None:
                accs.append(acc)
            per_clip.append({"file": lab["file"], "raw": raw, "wake_hit": hit, "accuracy": acc})
    finally:
        await stt.stop()
    return {
        "clips": len(per_clip),
        "wake_rate": round(wake_hits / wake_total, 3) if wake_total else None,
        "wake_total": wake_total,
        "word_accuracy": round(sum(accs) / len(accs), 3) if accs else None,
        "per_clip": per_clip,
    }
