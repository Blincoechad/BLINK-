"""
Brain router — picks a provider per turn and falls back automatically.

auto routing (BLINK_BRAIN=auto):
  - quick chat & simple tool use                         -> Groq (free, fast)
  - private data, developer jobs, complex reasoning      -> Claude Code (free, subscription)
  - Groq down / out of quota                             -> Claude Code, with a spoken heads-up
  - Anthropic API (paid) joins only if a key is set AND the daily budget is > 0

claude-first routing (BLINK_BRAIN=claude_first):
  - every turn tries Claude Code first (free on the subscription)
  - if it fails, times out or hits its limit -> Groq (free), except private turns, which
    never go to Groq -> the paid API only if a key is set AND the budget is > 0

Privacy: tool results marked private (email bodies, texts, contacts, memories, calendar) are never
sent to Groq. Calendar questions are private turns from the start (is_calendar). If a private tool result appears mid-turn the agent re-routes to "private",
and when older private results sit in history we redact them for Groq.

The router yields the providers' BrainEvents plus one extra kind:
    BrainEvent("notice", text="...")  — something BLINK should say/show (fallback, quota warning)
"""
from __future__ import annotations

import logging
import re
import time
from typing import AsyncIterator

from blink.brain.anthropic_api import AnthropicAPIProvider
from blink import net
from blink.brain.base import BrainEvent, BrainProvider, Offline, ProviderError, ProviderUnavailable, QuotaExceeded
from blink.brain.claude_code import ClaudeCodeProvider
from blink.brain.groq_provider import GroqProvider
from blink.config import Settings, settings as default_settings
from blink.cost.tracker import CostTracker, get_tracker

log = logging.getLogger("blink.brain.router")

PRIVATE_PATTERNS = re.compile(
    r"^\W*(please\s+)?(text|message|imessage|call|ring|phone|facetime)\s+\w+|"
    r"\b(e-?mails?|inbox|gmail|unread|text(s|ed|ing)? (from|to|me)|messages? from|imessage|contacts?|phone number|"
    r"remember|recall|forget|memory|what do you know about me|my (password|address|bank|budget|money|salary|account)|"
    r"read (my|the) (texts?|messages?)|spend|spent|balance)\b",
    re.I,
)
DEV_PATTERNS = re.compile(
    r"\b(scaffold|refactor|write (a|the|me a) (script|function|program|component|app|class|test)|"
    r"build (me )?(a|an|the) (app|site|website|project|page|component|api|tool)|create (a|an|the)? ?(new )?(react|vite|node|python|web) ?(app|project)|"
    r"fix (the|this|my) (bug|code|build|error)|debug|multi-?file|code review|implement)\b",
    re.I,
)
COMPLEX_PATTERNS = re.compile(
    r"\b(explain (in detail|thoroughly|step by step)|analy[sz]e|in depth|deep dive|pros and cons|compare .* (and|vs|versus)|"
    r"plan (out|my)|strategy|essay|step[- ]by[- ]step|think (hard|carefully))\b",
    re.I,
)

_DAY = (r"(?:today|tonight|tomorrow|(?:this|next) (?:week|month|morning|afternoon|evening)|(?:the |this |next )?weekend|"
        r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?)")
# Questions about his schedule, and requests to add to it.
CALENDAR_PATTERNS = re.compile(
    r"\b(?:calendars?|agenda|appointments?|days? off|(?:my|any|next|the|a|work) shifts?|shifts (?:do|this|next|are))\b|"
    r"\bmy (?:\w+ )?(?:schedule|meetings?|events?|day|week|weekend)\b|\b(?:any|next|upcoming) (?:\w+ )?(?:meetings?|events?)\b|"
    r"(?<!how )\b(?:do|did|will|should) i (?:have to |need to |got to )?(?:work|go in|be at work)\b(?! (?:out|with|around|this|it)\b)|"
    r"\b(?:am|was) i (?:\w+ )?(?:working|free|busy|off|scheduled|booked)\b|\bi(?:'m| am) (?:working|scheduled)\b|"
    r"\bwork (?:schedule|" + _DAY + r")\b|\b(?:next|when) (?:do |am )?i (?:next )?work\b|"
    r"\b(?:what do i have|what have i got|what am i doing|what i have|do i have (?:any\w*|something|plans|class|work))\b|"
    r"\bwhat(?:'?s| is) (?:on|happening|planned|coming up)\b.{0,20}\b" + _DAY + r"\b|"
    r"\b(?:add|put|schedule|book|pencil in|create)\b.{2,}\b(?:" + _DAY + r"|at \d|\d ?[ap]\.?m|at noon|"
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december) \d)",
    re.I,
)

ROUTES = ("fast", "private", "dev", "complex")

# After a provider fails, skip it for this long while another one can answer, so a stalled brain
# doesn't cost a timeout (and a spoken "switching" notice) on every tool round of the same request.
FAIL_COOLDOWN_S = 60
QUOTA_COOLDOWN_S = 300


# "Switch Calendar to week view", "open my calendar": the app on his screen, not a question about his schedule.
_CALENDAR_APP = re.compile(r"\b(?:open|launch|switch|close|quit|focus|show me)\b(?: \w+){0,2} calendar\b(?! (?:for|on))"
                           r"(?!.*\b(?:what|when|do i|am i|tell me|add)\b)", re.I)


def is_calendar(text: str) -> bool:
    t = (text or "").replace("\u2019", "'")
    return bool(CALENDAR_PATTERNS.search(t)) and not _CALENDAR_APP.search(t)


def classify(text: str) -> str:
    """Decide what kind of turn this is from the user's words."""
    if DEV_PATTERNS.search(text):
        return "dev"
    if PRIVATE_PATTERNS.search(text) or is_calendar(text):
        return "private"
    if COMPLEX_PATTERNS.search(text) or len(text) > 400:
        return "complex"
    return "fast"


def redact_private(messages: list[dict]) -> list[dict]:
    """Replace private messages (and what private tools were asked) so they never reach a non-private provider."""
    out = []
    for m in messages:
        if m.get("private"):
            m = {**m, "content": "[private content withheld from this model]"}
            if m.get("tool_calls"):
                m["tool_calls"] = [{**tc, "function": {**tc["function"], "arguments": {}}} for tc in m["tool_calls"]]
        out.append(m)
    return out


class BrainRouter:
    def __init__(self, cfg: Settings | None = None, tracker: CostTracker | None = None,
                 providers: dict[str, BrainProvider] | None = None) -> None:
        self.cfg = cfg or default_settings
        self._tracker = tracker
        self.providers: dict[str, BrainProvider] = providers or {
            "groq": GroqProvider(self.cfg, tracker),
            "claude_code": ClaudeCodeProvider(self.cfg, tracker),
            "anthropic_api": AnthropicAPIProvider(self.cfg, tracker),
        }
        self._warned: set[str] = set()
        self.last_provider: str | None = None
        self.current_provider: str | None = None     # the one streaming right now (for the turn trace)
        self._cooling: dict[str, float] = {}         # provider -> time it may be tried first again

    @property
    def tracker(self) -> CostTracker:
        return self._tracker or get_tracker()

    # ------------------------------------------------------------------ order
    def order(self, route: str) -> list[str]:
        """Provider names to try, best first, for this kind of turn."""
        paid = "anthropic_api" if self.providers.get("anthropic_api") and self.providers["anthropic_api"].available() else None
        forced = self.cfg.brain
        if forced == "claude_first":
            seq = ["claude_code", "groq", paid]
        elif forced in ("groq", "claude_code", "anthropic_api"):
            rest = [p for p in ("groq", "claude_code", "anthropic_api") if p != forced]
            seq = [forced] + rest
        elif route == "fast":
            seq = ["groq", paid, "claude_code"]
        else:  # private / dev / complex
            seq = [paid, "claude_code"] if route != "dev" else ["claude_code", paid]
            if route == "complex":
                seq.append("groq")  # complex but not private: Groq is an acceptable last resort
        seq = [p for p in seq if p and p in self.providers]
        if route == "private":
            seq = [p for p in seq if p != "groq"]  # never send private data to Groq
        if "anthropic_api" in seq and not paid:
            seq.remove("anthropic_api")
        # de-duplicate, keep order
        return list(dict.fromkeys(seq))

    def status(self) -> dict:
        return {name: p.available() for name, p in self.providers.items()}

    # ------------------------------------------------------------------ stream
    async def stream(self, system: str, messages: list[dict], tools: list[dict] | None = None,
                     route: str = "fast", fast_model: bool = False,
                     public_system: str | None = None) -> AsyncIterator[BrainEvent]:
        """public_system: what Groq gets instead of `system`, when that holds something private."""
        tried: list[str] = []
        last_error: Exception | None = None
        candidates = [n for n in self.order(route) if self.providers[n].available()]
        now = time.monotonic()
        fresh = [n for n in candidates if self._cooling.get(n, 0) <= now]
        if fresh and fresh != candidates:
            log.info("skipping %s (failed recently)", [n for n in candidates if n not in fresh])
            candidates = fresh
        for name in candidates:
            provider = self.providers[name]
            if tried:
                yield BrainEvent("notice", text=self._fallback_line(tried[-1], name, last_error))
            tried.append(name)
            self.current_provider = name
            msgs = messages if name != "groq" else redact_private(messages)
            prompt = public_system if name == "groq" and public_system is not None else system
            yielded_text = False
            try:
                last = name == candidates[-1] and getattr(provider, "can_be_patient", False)
                async for ev in provider.stream(prompt, msgs, tools, fast=fast_model, **({"patient": True} if last else {})):
                    if ev.type == "text":
                        yielded_text = True
                    yield ev
                self.last_provider = name
                self._cooling.pop(name, None)
                warn = self._quota_warning(name)
                if warn:
                    yield BrainEvent("notice", text=warn)
                return
            except (QuotaExceeded, ProviderUnavailable, ProviderError) as e:
                log.warning("provider %s failed: %s", name, e)
                last_error = e
                if isinstance(e, Offline):
                    raise                   # no network: the others can't help, and none of them is at fault
                if not yielded_text and not isinstance(e, (QuotaExceeded, ProviderUnavailable)) and await net.is_offline():
                    raise Offline("the Mac is offline") from e
                self._cooling[name] = time.monotonic() + (QUOTA_COOLDOWN_S if isinstance(e, QuotaExceeded)
                                                          else FAIL_COOLDOWN_S)
                if yielded_text:
                    # Can't cleanly restart half-way through a spoken reply.
                    yield BrainEvent("text", text=" My apologies, sir, I lost my train of thought.")
                    yield BrainEvent("done")
                    return
        raise ProviderUnavailable(
            "No brain is available. Add GROQ_API_KEY to .env or make sure Claude Code is installed and logged in."
            + (f" Last error: {last_error}" if last_error else "")
        )

    async def complete(self, system: str, messages: list[dict], route: str = "fast", fast_model: bool = True) -> str:
        """Non-streaming helper for cheap background checks."""
        out = []
        async for ev in self.stream(system, messages, None, route=route, fast_model=fast_model):
            if ev.type == "text":
                out.append(ev.text)
        return "".join(out).strip()

    # ------------------------------------------------------------------ messages
    def _fallback_line(self, old: str, new: str, err: Exception | None) -> str:
        pretty = {"groq": "Groq", "claude_code": "Claude", "anthropic_api": "the Anthropic API"}
        if isinstance(err, QuotaExceeded):
            why = f"{pretty.get(old, old)}'s quota is spent for now"
        elif isinstance(err, ProviderUnavailable):
            why = f"{pretty.get(old, old)} isn't available"
        else:
            why = f"{pretty.get(old, old)} isn't responding"
        slow = " — I'll be a touch slower" if new == "claude_code" else ""
        return f"{why}, sir. Switching to {pretty.get(new, new)}{slow}."

    def _quota_warning(self, name: str) -> str | None:
        if name not in ("groq", "claude_code"):
            return None
        q = self.tracker.quota(name)
        key = f"{name}:{q['level']}"
        if q["level"] == "warn" and q["day_pct"] >= 0.8 and key not in self._warned:
            self._warned.add(key)
            pretty = "Groq" if name == "groq" else "Claude Code"
            return f"Heads-up, sir: {pretty} is at {round(q['day_pct'] * 100)} percent of today's free quota."
        return None
