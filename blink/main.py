"""
BLINK orchestrator.

    python -m blink.main --text      # terminal chat (no microphone)
    python -m blink.main --voice     # push-to-talk / wake word voice loop in the terminal
    python -m blink.main             # everything: voice + wake word + UI server + proactive alerts
    python -m blink.main --server    # UI server + text input from the HUD, no microphone

Run `./run_blink.sh` to start the backend together with the Electron orb/HUD.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys

from blink import trace
from blink.agent import Agent
from blink.config import settings
from blink.cost.tracker import get_tracker
from blink.events import bus, set_main_loop
from blink.state import State, machine
from blink.tools.registry import load_all_tools, set_notifier

log = logging.getLogger("blink")

CYAN, DIM, RESET, AMBER = "\033[96m", "\033[2m", "\033[0m", "\033[33m"


def setup_logging(verbose: bool = False) -> None:
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(settings.logs_dir / "blink.log")]
    if verbose:
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    trace.configure(settings.logs_dir / "turns.jsonl", settings.turn_trace)
    for noisy in ("httpx", "httpcore", "apscheduler", "chromadb", "urllib3", "websockets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class Blink:
    """Wires the agent, tools, memory, voice, UI server and scheduler together."""

    def __init__(self) -> None:
        self.tools = load_all_tools()
        self.tracker = get_tracker()
        self.agent = Agent(tools=self.tools, tracker=self.tracker)
        self.voice = None          # blink.audio.pipeline.VoicePipeline (Phase 2/3)
        self.server = None         # blink.server.UIServer (Phase 6)
        self.scheduler = None      # blink.proactive.scheduler.ProactiveScheduler (Phase 7)
        self.alerts_held = False
        self._register_intents()
        self._wire_optional_parts()
        set_notifier(self.speak_alert)       # background jobs (e.g. Claude Code builds) report back out loud

    # ------------------------------------------------------------------ wiring
    def _register_intents(self) -> None:
        a = self.agent

        async def quota(_t: str) -> str:
            return self.tracker.spoken_summary()

        async def spend(_t: str) -> str:
            s = self.tracker.summary()
            if s["spent_today"] == 0 and s["spent_month"] == 0:
                return "Not a penny, sir. Everything's running on the free stack."
            return (f"{s['spent_today']:.2f} dollars today and {s['spent_month']:.2f} this month, "
                    f"against a daily budget of {s['budget']:.2f}.")

        async def hold(_t: str) -> str:
            self.alerts_held = True
            bus.emit("status", {"panel": "alerts", "held": True})
            return "Holding your alerts, sir. Say 'resume alerts' when you want them back."

        async def resume(_t: str) -> str:
            if self.scheduler:
                return await self.scheduler.resume()    # also reads out what came in while held
            self.alerts_held = False
            bus.emit("status", {"panel": "alerts", "held": False})
            return "Alerts are back on."

        async def show_hud(_t: str) -> str:
            bus.emit("ui_command", {"command": "open_hud"})
            return "HUD's up, sir."

        async def hide_hud(_t: str) -> str:
            bus.emit("ui_command", {"command": "close_hud"})
            return "Very good."

        async def mute(_t: str) -> str:
            machine.set_muted(True)
            return "Microphone muted."

        a.add_intent(r"\b(how much|what'?s( my)?|check( my)?) (free )?quota\b|\bquota (do i have )?left\b|\bhow much quota\b", quota)
        a.add_intent(r"\bwhat (have i|did i|have we) spent\b|\bhow much (have i|did i) spen[dt]\b|\bspending so far\b", spend)
        a.add_intent(r"\bhold (my|all|the) alerts\b|\b(pause|mute) (my )?alerts\b|\bno (more )?alerts\b", hold)
        a.add_intent(r"\b(resume|unhold|restore|turn on) (my )?alerts\b", resume, private=True)     # reads out held calendar alerts
        a.add_intent(r"\b(show|open|bring up) (me )?the hud\b", show_hud)
        a.add_intent(r"\b(hide|close) the hud\b", hide_hud)
        a.add_intent(r"^\W*(blink\W*)?mute (the )?(mic|microphone)\W*$", mute)

    def _wire_optional_parts(self) -> None:
        """Attach later-phase features when their modules are present."""
        try:
            from blink.tools.google import calendar_ready, feed
            if calendar_ready():
                self.agent.context.set_calendar_source(feed.today, feed.brief)
        except ImportError:
            pass
        try:
            from blink.memory.long_term import get_long_term
            lt = get_long_term()
            self.agent.memory_retriever = lt.relevant_for_prompt
        except Exception as e:
            log.info("long-term memory unavailable: %s", e)
        if settings.screen_vision:
            from blink.vision import ScreenVision, register_screen_tool
            vision = ScreenVision(settings, self.tracker)
            self.agent.screen_reader = vision.answer
            register_screen_tool(self.tools, vision, self.agent.persona)
        try:
            from blink.proactive.briefing import register_briefing_intent
            register_briefing_intent(self)
        except ImportError:
            pass

    def startup_report(self) -> list[str]:
        lines = []
        status = self.agent.router.status()
        brains = [n for n, ok in status.items() if ok]
        lines.append(f"Brains available: {', '.join(brains) or 'NONE'} (mode: {settings.brain})")
        for m in settings.missing_report():
            lines.append(f"Off: {m}")
        t = self.agent.tools.get("operate_mac") if hasattr(self.agent.tools, "get") else None
        if t is not None and t.is_available():
            apps = ", ".join(settings.screen_control_apps)
            lines.append(f"Screen control: on (operate_mac available; apps: {apps}; "
                         f"{settings.screen_control_max_actions} steps / {settings.screen_control_max_seconds} s)")
        else:
            lines.append("Screen control: off (SCREEN_CONTROL=off)")
        return lines

    # ------------------------------------------------------------------ modes
    async def run_text(self) -> None:
        print(f"{CYAN}BLINK online — text mode.{RESET} Type 'quit' to exit.")
        for line in self.startup_report():
            print(f"{DIM}  {line}{RESET}")
        loop = asyncio.get_running_loop()
        while True:
            try:
                user = await loop.run_in_executor(None, lambda: input(f"\n{AMBER}You ›{RESET} "))
            except (EOFError, KeyboardInterrupt):
                break
            if user.strip().lower() in ("quit", "exit", ":q"):
                break
            if not user.strip():
                continue
            first = True

            async def show(sentence: str) -> None:
                nonlocal first
                prefix = f"{CYAN}BLINK ›{RESET} " if first else ""
                first = False
                print(prefix + sentence, end=" ", flush=True)

            result = await self.agent.handle(user, show)
            ms = f"{result.first_token_ms:.0f}ms first token, " if result.first_token_ms else ""
            print(f"\n{DIM}  [{result.provider or 'local'} · {ms}{result.total_ms:.0f}ms total]{RESET}")
            machine.set(State.IDLE)
        print(f"{CYAN}Goodbye, sir.{RESET}")

    async def run_full(self, with_mic: bool = True, with_ui: bool = True, with_scheduler: bool = True,
                       wake_word: bool = True, silent: bool = False) -> None:
        """Voice loop + UI server + proactive scheduler, until Ctrl-C or 'Quit' from the orb."""
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass

        tasks = []
        if with_ui:
            from blink.server import UIServer
            self.server = UIServer(self)
            tasks.append(asyncio.create_task(self.server.run(stop)))
        from blink.audio.pipeline import VoicePipeline
        self.voice = VoicePipeline(self.agent, mic=with_mic, wake_word=wake_word)
        self.voice.speaker.silent = silent
        tasks.append(asyncio.create_task(self.voice.run(stop)))
        if with_scheduler:
            try:
                from blink.proactive.scheduler import ProactiveScheduler
                self.scheduler = ProactiveScheduler(self)
                self.scheduler.start()
            except Exception as e:
                log.warning("proactive scheduler unavailable: %s", e)

        for line in self.startup_report():
            log.info(line)
            print(f"{DIM}{line}{RESET}")
        await self.voice.say_now(f"BLINK online. Good to see you, {self._address()}.")
        await stop.wait()
        if self.scheduler:
            self.scheduler.shutdown()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _address(self) -> str:
        return "sir"

    async def speak_alert(self, text: str, level: str = "info") -> None:
        """Proactive speech (alerts, briefing, finished background jobs)."""
        bus.emit("alert", {"level": level, "text": text})
        bus.emit("transcript", {"who": "blink", "text": text, "proactive": True})
        if self.voice:
            await self.voice.say_now(text)
        else:
            print(f"\n{CYAN}BLINK (alert) ›{RESET} {text}")


def main() -> None:
    p = argparse.ArgumentParser(description="BLINK — Blincoe's Intelligent Network Kernel")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--text", action="store_true", help="terminal text chat")
    g.add_argument("--voice", action="store_true", help="terminal voice loop (no UI server)")
    g.add_argument("--server", action="store_true", help="UI server + HUD text input, no microphone")
    p.add_argument("--ptt", action="store_true", help="push-to-talk only (no wake word)")
    p.add_argument("--no-scheduler", action="store_true", help="disable proactive alerts")
    p.add_argument("--silent", action="store_true", help="don't play audio (testing)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    setup_logging(args.verbose)

    async def runner():
        set_main_loop(asyncio.get_running_loop())
        app = Blink()
        if args.text:
            await app.run_text()
        elif args.voice:
            await app.run_full(with_ui=False, with_scheduler=not args.no_scheduler, wake_word=not args.ptt,
                               silent=args.silent)
        elif args.server:
            await app.run_full(with_mic=False, with_scheduler=not args.no_scheduler, silent=args.silent)
        else:
            await app.run_full(with_scheduler=not args.no_scheduler, wake_word=not args.ptt, silent=args.silent)

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
