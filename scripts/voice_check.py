#!/usr/bin/env python3
"""
Say 20 commands to the real, running BLINK and see where each one breaks.

    ./run_blink.sh            (or the LaunchAgent) — BLINK must be running
    .venv/bin/python scripts/voice_check.py

For each command: press Enter, say it, and wait for BLINK to finish. The script reads
blink/logs/turns.jsonl to score the turn (wake missed / bad transcript / fallback / no tool /
wrong tool / slow) and keeps your clip in tests/voice_clips/labeled/ (gitignored, never leaves
this Mac). Those clips feed tests/test_voice_clips.py, the wake + STT regression test.

At the end it writes tests/voice_clips/report-<time>.json and prints a table.

Options:
    --only text,text_no     run just these commands (slugs from blink/voice_check.py)
    --skip-browser          leave out the 5 browser commands
    --label before|after    name for the report (for the before/after table)
"""
from __future__ import annotations

import argparse
import json
import shutil
import socket
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from blink.audio.clips import FLAG  # noqa: E402
from blink.config import settings  # noqa: E402
from blink.voice_check import COMMANDS, SLOW_MS, Command, Score, score, summary  # noqa: E402

TURNS = settings.logs_dir / "turns.jsonl"
CLIPS = settings.voice_clips_dir
WAIT_S = 45
SETTLE_S = 2.5          # after a reply, wait this long for a follow-up turn to be written


def blink_running() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", settings.ws_port), timeout=0.5):
            return True
    except OSError:
        return False


class Tail:
    """Read lines appended to a .jsonl file since the last call."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.pos = path.stat().st_size if path.exists() else 0

    def new(self) -> list[dict]:
        if not self.path.exists():
            return []
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            data = f.read()
        cut = data.rfind(b"\n") + 1           # only consume complete lines
        self.pos += cut
        rows = []
        for line in data[:cut].decode(errors="replace").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
        return rows


def wait_for_turn(turns: Tail, bursts: Tail) -> tuple[dict | None, list[dict]]:
    """The first completed voice turn after now (or None after WAIT_S), plus bursts heard meanwhile."""
    heard: list[dict] = []
    deadline = time.time() + WAIT_S
    while time.time() < deadline:
        heard += bursts.new()
        for row in turns.new():
            if row.get("source") in ("voice", "follow_up", "barge_in") and row.get("transcript") is not None:
                return row, heard
            if row.get("outcome") in ("no_speech", "blank_transcript", "stt_error"):
                return row, heard
        time.sleep(0.3)
    return None, heard


def keep_clips(i: int, cmd: Command, row: dict | None, heard: list[dict], labels: list[dict]) -> None:
    dest = CLIPS / "labeled"
    dest.mkdir(parents=True, exist_ok=True)
    stages = {s["stage"]: s for s in (row or {}).get("stages", [])}
    wake_clip = (stages.get("wake") or {}).get("clip")
    if not wake_clip and row is None:
        misses = [b for b in heard if b.get("kind") == "wake" and not b.get("hit")]
        wake_clip = misses[-1]["file"] if misses else None
    request_clip = (stages.get("audio") or {}).get("clip")
    two_breath = bool(request_clip) and bool(wake_clip)
    for kind, clip in (("wake", wake_clip), ("request", request_clip)):
        if not clip or not (CLIPS / clip).exists():
            continue
        name = f"{i:02d}_{cmd.slug}_{kind}.wav"
        shutil.copy(CLIPS / clip, dest / name)
        labels[:] = [x for x in labels if x["file"] != f"labeled/{name}"]
        labels.append({
            "file": f"labeled/{name}", "kind": kind,
            "wake": kind == "wake",
            # A wake clip said in one breath carries the request too; a two-breath one is just "Blink".
            "expected_request": "" if (kind == "wake" and two_breath) else cmd.request,
            "said": cmd.say,
        })


def show(i: int, s: Score) -> None:
    lat = f"{s.latency_ms} ms" if s.latency_ms is not None else "-"
    flag = "✅" if s.ok else "❌"
    slow = "  (slow)" if s.slow else ""
    print(f"   {flag} {s.result}{slow}   latency {lat}   provider {s.provider or '-'}   tools {s.tools or '-'}")
    if s.transcript:
        print(f"      heard: {s.transcript!r}")
    if s.detail:
        print(f"      {s.detail}")


def table(scores: list[Score]) -> str:
    lines = ["| # | Command | Result | Latency | Provider | Tools | Heard |", "|---|---|---|---|---|---|---|"]
    for i, s in enumerate(scores, 1):
        res = s.result + (" + slow" if s.slow and s.ok else "")
        lat = f"{s.latency_ms} ms" if s.latency_ms is not None else "-"
        lines.append(f"| {i} | {s.command.say} | {res} | {lat} | {s.provider or '-'} | {', '.join(s.tools) or '-'} "
                     f"| {s.transcript} |")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", default="")
    ap.add_argument("--skip-browser", action="store_true")
    ap.add_argument("--label", default="run")
    args = ap.parse_args()

    cmds = COMMANDS
    if args.only:
        want = {x.strip() for x in args.only.split(",")}
        cmds = [c for c in COMMANDS if c.slug in want]
    if args.skip_browser:
        cmds = [c for c in cmds if not c.browser]

    if not blink_running():
        print("BLINK isn't running (nothing on port %d). Start it with ./run_blink.sh, then run this again."
              % settings.ws_port)
        return 1
    if not settings.turn_trace:
        print("TURN_TRACE is off in .env; turn it on (TURN_TRACE=1) and restart BLINK.")
        return 1

    CLIPS.mkdir(parents=True, exist_ok=True)
    labels_path = CLIPS / "labels.json"
    labels = json.loads(labels_path.read_text()) if labels_path.exists() else []
    flag = CLIPS / FLAG
    flag.touch()
    turns, bursts = Tail(TURNS), Tail(CLIPS / "bursts.jsonl")
    scores: list[Score] = []
    print(f"\nVoice check: {len(cmds)} commands. Speak at your normal distance and volume.")
    print("For each one: press Enter, say the line, and wait for BLINK to finish.\n")
    try:
        for i, cmd in enumerate(cmds, 1):
            while True:
                print(f"[{i}/{len(cmds)}] Say:  {cmd.say}")
                if cmd.note:
                    print(f"        ({cmd.note})")
                input("        Press Enter, then speak... ")
                turns.new(), bursts.new()          # ignore anything from before Enter
                row, heard = wait_for_turn(turns, bursts)
                answer_next = cmd.slug == "text"        # the "No." must follow inside the follow-up window
                if row is not None and not answer_next:
                    time.sleep(SETTLE_S)
                overheard = [b.get("raw", "") for b in heard if b.get("kind") == "wake" and not b.get("hit")]
                s = score(cmd, row, overheard)
                show(i, s)
                if answer_next:
                    break
                again = input("        Enter = next, r = retry this one: ").strip().lower()
                if again != "r":
                    break
            scores.append(s)
            keep_clips(i, cmd, row, heard, labels)
    except KeyboardInterrupt:
        print("\nStopped early; scoring what was said.")
    finally:
        flag.unlink(missing_ok=True)
        labels_path.write_text(json.dumps(labels, indent=1))
        # Unlabelled live clips may hold room conversation: don't keep them.
        shutil.rmtree(CLIPS / "live", ignore_errors=True)
        (CLIPS / "bursts.jsonl").unlink(missing_ok=True)

    if not scores:
        return 0
    summ = summary(scores)
    stamp = time.strftime("%Y%m%d-%H%M")
    report = {"label": args.label, "when": stamp, "slow_ms": SLOW_MS, "summary": summ,
              "turns": [{"slug": s.command.slug, "say": s.command.say, "result": s.result, "detail": s.detail,
                         "latency_ms": s.latency_ms, "slow": s.slow, "transcript": s.transcript,
                         "provider": s.provider, "tools": s.tools} for s in scores]}
    out = CLIPS / f"report-{args.label}-{stamp}.json"
    out.write_text(json.dumps(report, indent=1))
    print("\n" + table(scores))
    print(f"\nSuccess {summ['ok']}/{summ['total']} ({summ['success_rate']:.0%}), "
          f"median latency {summ['median_latency_ms']} ms, slow (> {SLOW_MS} ms): {summ['slow']}")
    print("Failures by stage:", summ["failures"] or "none")
    print(f"Report: {out}")
    print(f"Clips kept for the regression test: {len(labels)} in {CLIPS / 'labeled'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
