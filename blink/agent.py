"""
The Agent: one conversational turn, start to finish.

    reply = await agent.handle("text Mom on my way", speak=my_async_speak_fn)

Steps for each turn:
  1. Kill switch ("Blink, stand down" / "cancel") — stop everything, return to idle.
  2. A pending confirmation? A clear "yes" runs the tool; anything else cancels it.
  3. Local intents (quota, hold alerts, briefing...) and simple commands ("open Safari",
     "volume 40": blink/local_commands.py) that need no LLM.
  4. Build the system prompt: persona + situational context + relevant memories + summary.
  5. Stream the brain's reply, split into sentences, hand each sentence to `speak` while
     the rest is still generating. Run tool calls; `confirm` tools stop and ask first.
  6. Log latency and keep short-term memory tidy.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from blink import local_commands, trace
from blink.brain.base import Offline, ProviderUnavailable
from blink.brain.model_picker import pick_tier
from blink.brain.router import _DAY, BrainRouter, classify, is_calendar
from blink.config import Settings, settings as default_settings
from blink.context import SituationalContext
from blink.cost.tracker import CostTracker, get_tracker
from blink.events import EventBus, bus as default_bus
from blink.memory.short_term import Conversation
from blink.speech_text import SentenceSplitter, clean_for_speech
from blink.state import State, StateMachine, machine as default_machine
from blink.tools.registry import ToolRegistry, registry as default_registry
from blink.vision import is_screen_question

log = logging.getLogger("blink.agent")

Speak = Callable[[str], Awaitable[None]]

MAX_TOOL_ROUNDS = 5
CONFIRM_TTL = 90  # seconds a read-back stays valid

KILL_RE = re.compile(
    r"^\W*(?:(?:hey\s+)?blink\W*)?(stand down|cancel( that| it)?|never\s?mind|abort|stop( talking| that)?|be quiet|quiet|shut up|silence)\W*$"
    r"|\bstand down\b",
    re.I,
)
YES_RE = re.compile(
    r"^\W*(?:(?:yes|yeah|yep|yup|aye)(?:\s+(?:please|sir|blink))?|confirm(?:ed)?|do it|send it|go ahead|affirmative|proceed|"
    r"make the call|place (?:it|the call)|call (?:him|her|them)|delete it|push it|commit it|quit it|go for it|please do)\b",
    re.I,
)
# "Thanks, that's all" / "no" / "I'm good": end the back-and-forth and go back to waiting for "Blink".
DISMISS_RE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|alright|cool|great|perfect|awesome)\W*)?(?:(?:no|nope|nah)\W*)?"
    r"(?:(?:thanks?|thank you|cheers)(?:\s+(?:blink|sir|buddy|man))?\W*)?"
    r"(?:(?:that'?s|that is) (?:all|it|everything)(?: for now)?|i'?m (?:good|done|all set)|we'?re (?:good|done)|"
    r"nothing else|all set|good ?bye|bye|later|see you|that'?ll be all|no thanks?|thanks?|thank you|cheers|"
    r"no|nope|nah)?(?:\s+(?:blink|sir|buddy|man))?\W*$",
    re.I,
)

# Requests to act on the screen ("click the first result", "scroll down", "type hello in the search box").
SCREEN_CONTROL_RE = re.compile(
    r"\b(?:click|double[- ]click|right[- ]click|tap|scroll|press (?:the|that|enter|return)|hit (?:the|enter|return)|"
    r"type (?:in|into|this|that|the|\w+ (?:in|into))|fill (?:in|out)|select the|choose the|pick the|check the box|"
    r"open the (?:first|second|third|last|top|next) (?:result|link|one|tab)|first result|next page|go back a page|"
    r"switch (?:\w+ )?to (?:\w+ )?view|in (?:safari|chrome|google chrome)\b)",
    re.I,
)

# "and Saturday?", "what about next week?", "where is it?" straight after a calendar answer.
FOLLOW_UP_RE = re.compile(r"^\W*(?:and|what about|how about|then|what time|which|who|where|when|is (?:it|that)|are (?:they|those)|"
                          r"the|also|make|move|at|on|actually|until|for)\b|\b" + _DAY + r"\b", re.I)

NEGATION_RE = re.compile(r"\b(no|not|don'?t|wait|hold on|stop|cancel|never)\b", re.I)

# Keyword -> tool categories. Sending only relevant tools keeps each Groq request small
# (free-tier token limits) and helps the model pick the right one.
CATEGORY_KEYWORDS = {
    "mac": r"\b(open|launch|quit|close|focus|switch to|app|apps|window|minimi[sz]e|maximi[sz]e|full ?screen|move|resize|"
           r"volume|louder|quieter|mute|brightness|dim|brighter|screenshot|screen ?shot|clipboard|copy|paste|lock|sleep|"
           r"restart|shortcut|do not disturb|focus mode|url|website|file|folder|finder|running)\b",
    "phone": r"\b(text|texts|message|messages|imessage|sms|call|ring|phone|facetime|contact|number)\b",
    "google": r"\b(e-?mails?|inbox|gmail|unread|reply|draft|calendar|schedule|meeting|event|appointment|tomorrow|today|"
              r"next|class|shifts?|agenda|free|busy|work|working|day off|week|weekend|add|book|"
              r"(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b",
    "dev": r"\b(project|scaffold|server|dev server|npm|node|vite|python script|run (the )?script|git|commit|push|status|"
           r"build|code|repo folder|trash|delete)\b",
    "github": r"\b(github|repo|repos|repositories|pull requests?|prs?|issues?|commits?)\b",
    "info": r"\b(search|look up|google it|news|headlines|stock|stocks|share price|crypto|bitcoin|btc|ethereum|eth|"
            r"price of|summari[sz]e|article|link|url|wikipedia|who is|what is|weather|forecast|rain|temperature)\b",
    "my_apps": r"\b(job|jobs|application|applications|jobfisher|interview|budget|spend|left this week|money|"
               r"mybudgetdash|expenses?)\b",
    "home": r"\b(lights?|lamp|plug|thermostat|temperature in|heat|cool|ac|air conditioning|home assistant|scene)\b",
    "memory": r"\b(remember|recall|forget|what do you know|do you remember|note that|my favou?rite)\b",
}
CORE_CATEGORIES = {"core", "memory"}

# "Open WebsiteBuild" must end in a tool call, not a reply that only *says* it opened something.
ACTION_REQUEST_RE = re.compile(r"\b(open|launch|pull up|bring up|show me|reveal)\b", re.I)
CLAIMS_DONE_RE = re.compile(r"\b(opening|opened|(?:it's|is|now|'s) open|launching|launched|pull(?:ing|ed) up|"
                            r"bringing up|brought up|here (?:it is|you go)|there you go|on (?:your|the) screen)\b"
                            r"|\bdone,? sir\b|\ball done\b", re.I)
NO_TOOL_NUDGE = ("You replied as if the action was done, but you did not call any tool, so nothing happened. "
                 "Call the right tool now (find_and_open for a file or folder he named, open_app for an app, "
                 "open_url for a website). Don't reply in text first.")


def select_categories(text: str, previous: set[str] | None = None) -> set[str]:
    cats = set(CORE_CATEGORIES)
    for cat, pattern in CATEGORY_KEYWORDS.items():
        if re.search(pattern, text, re.I):
            cats.add(cat)
    # Short follow-ups ("and tomorrow?", "do that again") reuse the last turn's tools.
    if previous and len(text.split()) <= 8:
        cats |= previous
    return cats


@dataclass
class PendingAction:
    call: dict
    readback: str
    created: float = field(default_factory=time.time)
    route: str = "fast"
    cancel_call: dict | None = None     # run when he says no / cancels / it times out (e.g. end a paused job)


@dataclass
class TurnResult:
    reply: str = ""
    provider: str | None = None
    killed: bool = False
    awaiting_confirmation: bool = False
    first_token_ms: float | None = None
    total_ms: float | None = None
    tools_used: list[str] = field(default_factory=list)
    redact_reply: bool = False    # the reply read back text to be typed: logs keep only its length


Intent = tuple[re.Pattern, Callable[[str], Awaitable[str | None]], bool]      # bool: the reply is private


class Agent:
    def __init__(self, router: BrainRouter | None = None, tools: ToolRegistry | None = None,
                 context: SituationalContext | None = None, conversation: Conversation | None = None,
                 cfg: Settings | None = None, tracker: CostTracker | None = None, bus: EventBus | None = None,
                 state: StateMachine | None = None) -> None:
        self.cfg = cfg or default_settings
        self.router = router or BrainRouter(self.cfg, tracker)
        self.tools = tools or default_registry
        self.context = context or SituationalContext(self.cfg)
        self.conversation = conversation or Conversation(self.cfg.conversation_idle_min, self._summarize)
        self._tracker = tracker
        self.bus = bus or default_bus
        self.state = state or default_machine
        self.pending: PendingAction | None = None
        self.intents: list[Intent] = []
        self.memory_retriever: Callable[[str], Awaitable[str]] | None = None   # set in Phase 5
        # "On my screen, ..." -> (question, persona) -> (reply, provider). Set by main (blink.vision).
        self.screen_reader: Callable[[str, str], Awaitable[tuple[str, str | None]]] | None = None
        self.on_kill: Callable[[], Awaitable[None]] | None = None              # voice layer stops audio
        self._last_categories: set[str] = set()
        self._persona_template = self.cfg.persona_path.read_text()
        self._cancelled = False
        self._calendar_turn = False      # is this turn about his calendar? (never sent to Groq)
        self._was_answering = False      # was this sentence a reply to BLINK's question?
        self.conversation_over = False   # set when he dismisses BLINK; the voice loop stops listening

    @property
    def tracker(self) -> CostTracker:
        return self._tracker or get_tracker()

    # ------------------------------------------------------------------ setup
    def add_intent(self, pattern: str, handler: Callable[[str], Awaitable[str | None]], private: bool = False) -> None:
        """private: the reply may hold calendar or email details, so it's kept away from Groq afterwards."""
        self.intents.append((re.compile(pattern, re.I), handler, private))

    def persona(self) -> str:
        return self._persona_template.replace("{user_name}", self.cfg.user_name)

    async def system_prompt(self, user_text: str) -> str:
        parts = [self.persona(), await self.context.build(calendar=self._calendar_turn)]
        if self._screen_control_turn(user_text):
            parts.append("# This request\nHe wants something done on his screen. Call operate_mac with his words "
                         "as the goal (add the app or site he means, if it's clear from the conversation), unless "
                         "one direct tool does the whole thing. Don't say you can't click or scroll: you can.")
        if self.memory_retriever:
            try:
                mem = await self.memory_retriever(user_text)
                if mem:
                    parts.append("# Things you remember about him (use naturally, don't recite)\n" + mem)
            except Exception as e:
                log.info("memory retrieval failed: %s", e)
        if self.conversation.summary:
            parts.append(self._summary_part())
        return "\n\n".join(parts)

    def _summary_part(self) -> str:
        return "# Earlier in this conversation\n" + self.conversation.summary

    def _public_prompt(self, system: str) -> str:
        """The system prompt as Groq may see it: without a summary that covers private messages."""
        if self.conversation.summary and self.conversation.summary_private:
            return system.removesuffix(self._summary_part()).rstrip()
        return system

    def _about_calendar(self, text: str) -> bool:
        """His schedule: by the words, or a short follow-up to a calendar answer."""
        return is_calendar(text) or (self._calendar_turn and len(text.split()) <= 8 and bool(FOLLOW_UP_RE.search(text)))

    def cancel(self) -> None:
        """Called by the voice layer on barge-in: stop generating as soon as possible."""
        self._cancelled = True

    # ------------------------------------------------------------------ turn
    async def handle(self, user_text: str, speak: Speak, stt_ms: float | None = None,
                     log_latency: bool = True) -> TurnResult:
        started = time.time()
        self._log_latency = log_latency
        self._cancelled = False
        self.conversation_over = False
        text = user_text.strip()
        result = TurnResult()
        if not text:
            return result
        self._own_trace = trace.current() is None
        if self._own_trace:
            trace.begin("text")
        trace.set(transcript=text)
        self.bus.emit("transcript", {"who": "user", "text": text})
        await self.conversation.maybe_reset()

        async def say(line: str) -> None:
            line = clean_for_speech(line)
            if not line:
                return
            result.reply = (result.reply + " " + line).strip()
            await speak(line)

        # 1. kill switch
        if KILL_RE.search(text):
            pending, self.pending = self.pending, None
            await self._cancel_pending(pending)
            result.killed = True
            if self.on_kill:
                await self.on_kill()
            trace.set(path="kill")
            self.conversation_over = True
            await say("Standing down.")
            self._finish(result, started, stt_ms, text)
            self.state.set(State.IDLE)
            return result

        # 2. pending confirmation
        if self.pending:
            trace.set(path="confirmation")
            await self._resolve_pending(text, say, result)
            self._finish(result, started, stt_ms, text)
            return result

        # 2b. "thanks, that's all" -> stop the back-and-forth
        if DISMISS_RE.match(text):
            trace.set(path="dismiss")
            self.conversation_over = True
            self.conversation.add_user(text)
            line = "Very good, sir."
            self.conversation.add_assistant(line)
            await say(line)
            self._finish(result, started, stt_ms, text)
            self.state.set(State.IDLE)
            return result

        # 3. local intents
        for pattern, handler, private in self.intents:
            if pattern.search(text):
                trace.set(path="local_intent", intent=pattern.pattern[:60])
                self.state.set(State.THINKING)
                reply = await handler(text)
                if reply:
                    self.conversation.add_user(text)
                    self.conversation.add_assistant(reply)
                    if private:
                        self.conversation.seal(len(self.conversation.messages) - 1)
                    splitter = SentenceSplitter()
                    for sentence in splitter.feed(reply) + splitter.flush():
                        await say(sentence)
                    self._finish(result, started, stt_ms, text)
                    return result

        # 3a. "open Safari", "volume 40", "what time is it": done here, no brain
        if self.cfg.local_commands and await self._run_local_command(text, say, result):
            self._finish(result, started, stt_ms, text)
            return result

        # 3b. "on my screen, ..." -> look at the monitors
        if self.screen_reader and is_screen_question(text) and not self._screen_control_turn(text):
            await self._answer_from_screen(text, say, result)
            self._finish(result, started, stt_ms, text)
            return result

        # 4-5. the brain
        self.state.set(State.THINKING)
        self._calendar_turn = self._about_calendar(text)
        route = "private" if self._calendar_turn else classify(text)
        trace.set(path="brain", route=route)
        self._was_answering = self._answering()
        self.conversation.add_user(text)
        turn_start = len(self.conversation.messages) - 1
        try:
            try:
                await self._run_brain(text, route, say, result, started)
            finally:
                self._seal_turn(turn_start, result)
        except Offline:
            log.warning("offline: no brain can be reached")
            trace.set(outcome="offline")
            line = "We're offline, sir."
            self.conversation.add_assistant(line)
            await say(line)
        except ProviderUnavailable as e:
            log.error("no brain: %s", e)
            self.state.error(str(e))
            await say("I'm afraid I've no brain to think with at the moment, sir. Check the Groq key or that Claude Code is logged in.")
        await self.conversation.maybe_trim()
        self._finish(result, started, stt_ms, text)
        return result

    def _seal_turn(self, start: int, result: TurnResult) -> None:
        """What a private tool or the calendar told him mustn't reach Groq in a later turn: not the result,
        not BLINK's own answer, and for the calendar not his words either ("add dentist Tuesday at 3")."""
        used = [t for t in (self.tools.get(n) for n in result.tools_used) if t is not None]
        if any(t.name.startswith("calendar_") for t in used):
            self._calendar_turn = True
        if self._calendar_turn or any(t.private for t in used):
            self.conversation.seal(start, include_user=self._calendar_turn)

    def _answering(self) -> bool:
        """Was BLINK's last line a question? Then this may be the answer to it."""
        last = self.conversation.messages[-1] if self.conversation.messages else {}
        return last.get("role") == "assistant" and str(last.get("content") or "").rstrip().endswith("?")

    async def _run_local_command(self, text: str, say: Speak, result: TurnResult) -> bool:
        """Do a simple command without the brain. False = not handled, carry on as usual."""
        cmd = None if self._answering() else local_commands.parse(text)
        if cmd is None:
            return False
        self.state.set(State.THINKING)
        reply = local_commands.time_reply(self.context.now()) if cmd.kind == "time" else ""
        for name, args in cmd.tries:
            tool = self.tools.get(name)
            if tool is None or not tool.is_available() or await tool.needs_confirmation(args):
                continue
            trace.mark("tool_call", tool=name, args=json.dumps(args), local=True)
            outcome = await self.tools.execute(name, args)
            line = (cmd.reply or outcome.spoken) if outcome.ok else ""
            trace.mark("tool_result", tool=name, ok=bool(line))
            if line:
                result.tools_used.append(name)
                reply = line
                break
        if not reply:
            return False
        trace.set(path="local_command", command=cmd.kind)
        self.conversation.add_user(text)
        if result.tools_used:
            # Remember it as a real tool call, so the brain doesn't learn to say "Opening it" without acting,
            # and keep the Mac tools at hand for "now make it full screen".
            call = {"id": f"local_{int(time.time() * 1000)}", "name": name, "arguments": args}
            self.conversation.add_assistant("", [call])
            self.conversation.add_tool_result(call["id"], name, outcome.content, private=outcome.private)
            self._last_categories = {tool.category} - CORE_CATEGORIES
        self.conversation.add_assistant(reply)
        await say(reply)
        return True

    async def _run_brain(self, text: str, route: str, say: Speak, result: TurnResult, started: float) -> None:
        cats = select_categories(text, self._last_categories)
        self._last_categories = cats - CORE_CATEGORIES
        tool_schemas = self.tools_for(cats)
        system = await self.system_prompt(text)
        public_system = self._public_prompt(system)

        order = [p for p in self.router.order(route) if self.router.providers[p].available()]
        trace.mark("brain_start", order=order, tool_count=len(tool_schemas), categories=sorted(cats))
        if route != "fast" and not self._calendar_turn and order and order[0] == "claude_code":
            await say("One moment, sir.")

        tier = pick_tier(text, route, extra_tools=bool(select_categories(text) - CORE_CATEGORIES),
                         answering=self._was_answering) if self.cfg.model_picker else "standard"
        trace.set(tier=tier)

        wants_action = bool(ACTION_REQUEST_RE.search(text))
        nudged = False
        started_lines: set[str] = set()
        for _round in range(MAX_TOOL_ROUNDS):
            splitter = SentenceSplitter()
            text_out, calls, model = "", [], ""
            # Until a tool has run for an action request, hold the words back: they may be a false "Opening it".
            hold = wants_action and not result.tools_used
            held: list[str] = []

            async def out(sentence: str) -> None:
                if hold:
                    held.append(sentence)
                else:
                    await say(sentence)

            async for ev in self.router.stream(system, self.conversation.history(), tool_schemas, route=route,
                                              fast_model=tier == "quick" and _round == 0,
                                              public_system=public_system):
                if self._cancelled:
                    break
                if ev.type == "text":
                    if result.first_token_ms is None:
                        result.first_token_ms = (time.time() - started) * 1000
                        trace.mark("first_token", provider=getattr(self.router, "current_provider", None))
                    text_out += ev.text
                    for sentence in splitter.feed(ev.text):
                        await out(sentence)
                elif ev.type == "tool_call":
                    calls.append(ev.tool_call)
                elif ev.type == "notice":
                    trace.mark("notice", text=ev.text)
                    self.bus.emit("alert", {"level": "info", "text": ev.text})
                    await say(ev.text)
                elif ev.type == "done":
                    model = ev.model
            result.provider = self.router.last_provider
            trace.set(model=model)
            trace.mark("brain_done", provider=result.provider, model=model, round=_round, tool_calls=[c["name"] for c in calls])
            for sentence in splitter.flush():
                await out(sentence)
            if hold and not calls and not self._cancelled and self._claims_without_acting(text_out):
                trace.mark("claimed_without_tool", reply=text_out)
                if not nudged:
                    log.warning("brain claimed an action without a tool call; asking it to call the tool: %r",
                                text_out[:120])
                    nudged = True
                    self.conversation.add({"role": "system", "content": NO_TOOL_NUDGE})
                    continue
                log.warning("brain still didn't call a tool for %r", text[:80])
                line = "I'm afraid I didn't manage to actually do that, sir. Could you say it again?"
                self.conversation.add_assistant(line)
                await say(line)
                return
            for sentence in held:
                await say(sentence)
            if self._cancelled:
                self.conversation.add_assistant(text_out + " [interrupted]")
                return

            if not calls:
                self.conversation.add_assistant(text_out)
                return

            self.conversation.add_assistant(text_out, calls)
            for call in calls:
                tool = self.tools.get(call["name"])
                result.tools_used.append(call["name"])
                if tool and await tool.needs_confirmation(call["arguments"]):
                    readback = tool.readback_text(call["arguments"])
                    self.pending = PendingAction(call=call, readback=readback, route=route)
                    self.conversation.add_tool_result(call["id"], call["name"],
                                                      "Not executed yet: waiting for Chad's spoken confirmation.")
                    # Any further calls in this batch are skipped until he answers.
                    for other in calls[calls.index(call) + 1:]:
                        self.conversation.add_tool_result(other["id"], other["name"], "Skipped.")
                    self.conversation.add_assistant(readback)
                    self.bus.emit("confirm_request", {"tool": call["name"], "args": call["arguments"], "text": readback})
                    result.awaiting_confirmation = True
                    trace.mark("confirm_request", tool=call["name"], args=self._trace_args(call))
                    await say(readback)
                    return
                self.bus.emit("status", {"panel": "activity", "text": f"Running {call['name']}"})
                trace.mark("tool_call", tool=call["name"], args=self._trace_args(call))
                if tool and tool.start_line and tool.start_line not in started_lines:
                    started_lines.add(tool.start_line)          # once per turn, even if the brain retries
                    await say(tool.start_line)
                outcome = await self.tools.execute(call["name"], call["arguments"])
                trace.mark("tool_result", tool=call["name"], ok=outcome.ok,
                           result="[private]" if outcome.private else outcome.content)
                ask = _confirm_request(outcome)
                if ask:
                    # The tool ran partway and now needs his spoken yes (a paused screen-control job).
                    self.conversation.add_tool_result(call["id"], call["name"],
                                                      "Paused: waiting for Chad's spoken yes. " + ask["question"],
                                                      private=outcome.private)
                    for other in calls[calls.index(call) + 1:]:
                        self.conversation.add_tool_result(other["id"], other["name"], "Skipped.")
                    await self._ask_yes(ask, route, say, result)
                    return
                self.conversation.add_tool_result(call["id"], call["name"], outcome.content, private=outcome.private)
                if outcome.private and (route in ("fast", "complex") or call["name"].startswith("calendar_")):
                    route = "private"   # private data must not go back to Groq
                if tool and tool.speaks_result and outcome.spoken and call is calls[-1]:
                    # A finished job already says what happened in one line: say it and end the turn.
                    self.conversation.add({"role": "assistant", "content": outcome.spoken,
                                           "private": outcome.private})
                    await say(outcome.spoken)
                    return
            # loop: let the brain read the tool results and answer
        await say("I've gone round in circles on that one, sir. Could you rephrase?")

    async def _answer_from_screen(self, text: str, say: Speak, result: TurnResult) -> None:
        trace.set(path="screen")
        self.state.set(State.THINKING)
        self.conversation.add_user(text)
        await say("Taking a look, sir.")
        trace.mark("screen_start")
        try:
            reply, provider = await self.screen_reader(text, self.persona())
        except Exception as e:
            log.exception("screen reader failed")
            reply, provider = "I couldn't get a look at your screen just now, sir.", None
            self.state.error(str(e))
        result.provider = provider
        trace.mark("screen_done", provider=provider)
        # The screen can show anything: keep this answer away from Groq in later turns.
        self.conversation.add({"role": "assistant", "content": f"(Looked at his screen.) {reply}", "private": True})
        splitter = SentenceSplitter()
        for sentence in splitter.feed(reply) + splitter.flush():
            await say(sentence)

    def _trace_args(self, call: dict) -> str:
        tool = self.tools.get(call["name"])
        args = tool.safe_args(call["arguments"]) if tool else call["arguments"]
        return json.dumps(args, default=str)

    async def _ask_yes(self, ask: dict, route: str, say: Speak, result: TurnResult) -> None:
        """A tool asked for confirmation mid-way: hold its continuation until he says yes."""
        call = {"id": f"resume_{int(time.time() * 1000)}", "name": ask["tool"], "arguments": ask.get("args", {})}
        cancel = ask.get("cancel_tool")
        self.pending = PendingAction(call=call, readback=ask["question"], route=route,
                                     cancel_call={"name": cancel, "arguments": ask.get("args", {})} if cancel else None)
        if ask.get("private"):
            # The question reads back what BLINK would type: keep it out of logs and away from Groq.
            self.conversation.add({"role": "assistant", "content": ask["question"], "private": True})
            result.redact_reply = True
        else:
            self.conversation.add_assistant(ask["question"])
        self.bus.emit("confirm_request", {"tool": ask["tool"], "args": {}, "text": ask["question"]})
        result.awaiting_confirmation = True
        trace.mark("confirm_request", tool=ask["tool"])
        await say(ask["question"])

    async def _cancel_pending(self, pending: PendingAction | None) -> None:
        if pending and pending.cancel_call:
            try:
                await self.tools.execute(pending.cancel_call["name"], pending.cancel_call["arguments"], confirmed=True)
            except Exception:
                log.exception("cancel hook failed")

    @staticmethod
    def _claims_without_acting(reply: str) -> bool:
        """A reply to an action request that says it's done (or says nothing) but isn't a question."""
        r = reply.strip()
        if r.endswith("?"):
            return False            # "Which one, sir?" is a fair answer
        return not r or bool(CLAIMS_DONE_RE.search(r))

    async def _resolve_pending(self, text: str, say: Speak, result: TurnResult) -> None:
        pending, self.pending = self.pending, None
        self.conversation.add_user(text)
        expired = time.time() - pending.created > CONFIRM_TTL
        if expired or not YES_RE.search(text) or NEGATION_RE.search(text):
            await self._cancel_pending(pending)
            line = "That request timed out, sir — cancelled." if expired else "Cancelled, sir."
            self.conversation.add({"role": "system", "content": f"{pending.call['name']} was cancelled; not executed."})
            self.conversation.add_assistant(line)
            await say(line)
            self.state.set(State.IDLE)
            return
        self.state.set(State.THINKING)
        call = pending.call
        result.tools_used.append(call["name"])
        trace.mark("tool_call", tool=call["name"], confirmed=True)
        outcome = await self.tools.execute(call["name"], call["arguments"], confirmed=True)
        trace.mark("tool_result", tool=call["name"], ok=outcome.ok,
                   result="[private]" if outcome.private else outcome.content)
        self.conversation.add({"role": "system", "content": f"{call['name']} executed after confirmation. Result: "
                               f"{outcome.content[:1500]}", "private": outcome.private})
        ask = _confirm_request(outcome)
        if ask:
            await self._ask_yes(ask, pending.route, say, result)
            return
        if outcome.ok:
            line = outcome.spoken or "Done, sir."
        else:
            err = (outcome.data or {}).get("error", "") if isinstance(outcome.data, dict) else ""
            line = outcome.spoken or f"That didn't go through, sir. {err}".strip()
            self.state.error(err or "tool failed")
        self.conversation.add_assistant(line)
        await say(line)

    def _screen_control_turn(self, text: str) -> bool:
        """'Click the first result', 'scroll down on my screen': acting on the screen, not asking about it."""
        if not SCREEN_CONTROL_RE.search(text):
            return False
        t = self.tools.get("operate_mac") if hasattr(self.tools, "get") else None
        return bool(t is not None and t.is_available())

    def tools_for(self, categories: set[str]) -> list[dict]:
        names = [n for n, t in self.tools.tools.items() if t.category in categories and t.is_available()]
        return self.tools.schemas(names)

    def _finish(self, result: TurnResult, started: float, stt_ms: float | None, text: str) -> None:
        result.total_ms = (time.time() - started) * 1000
        trace.mark("reply", text=f"[read-back, {len(result.reply)} characters]" if result.redact_reply else result.reply)
        trace.set(provider=result.provider or "local", tools=result.tools_used,
                  awaiting_confirmation=result.awaiting_confirmation)
        if getattr(self, "_own_trace", False):
            trace.end()
        self.bus.emit("transcript", {"who": "blink", "text": result.reply, "provider": result.provider})
        if not getattr(self, "_log_latency", True):
            return
        try:
            self.tracker.log_latency(result.provider or "local", stt_ms, result.first_token_ms, None,
                                     result.total_ms, text)
        except Exception:
            pass

    # ------------------------------------------------------------------ helpers
    async def _summarize(self, previous: str, messages: list[dict]) -> str:
        """Cheap summary for short-term memory (Groq fast model, else Claude Code haiku)."""
        transcript = "\n".join(
            f"{m['role']}: {m.get('content') or ''}" for m in messages
            if m["role"] in ("user", "assistant") and m.get("content")
        )[-6000:]
        prompt = (f"Previous summary: {previous or 'none'}\n\nNew conversation:\n{transcript}\n\n"
                  "Write a 2-4 sentence summary of what Chad asked and what was done, for BLINK's memory.")
        has_private = self.conversation.summary_private or any(m.get("private") for m in messages)
        return await self.router.complete("You summarise conversations tersely.",
                                          [{"role": "user", "content": prompt}],
                                          route="private" if has_private else "fast", fast_model=True)

    async def one_shot(self, prompt: str, route: str = "fast") -> str:
        """A single LLM call outside the conversation (alerts, briefing wording)."""
        return await self.router.complete(self.persona(), [{"role": "user", "content": prompt}], route=route,
                                          fast_model=False)


def _confirm_request(outcome) -> dict | None:
    """A tool result shaped {"confirm": {"question", "tool", "args", "cancel_tool"}} asks for a spoken yes."""
    data = outcome.data if isinstance(outcome.data, dict) else None
    ask = data.get("confirm") if data else None
    return ask if isinstance(ask, dict) and ask.get("question") and ask.get("tool") else None


def tool_result_json(data) -> str:
    return data if isinstance(data, str) else json.dumps(data, default=str)
