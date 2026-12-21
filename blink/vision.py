"""
Screen vision: "Blink, on my screen, what does this error mean?"

When a turn says "on my screen" (or "on my monitor", "what am I looking at", ...),
the agent skips the normal brain and calls `ScreenVision.answer()`:

  1. Capture every monitor at that moment (`screencapture -x`, one file per display),
     shrink each to SCREEN_VISION_MAX_PX on its long side as JPEG (`sips`).
  2. Ask a Claude that can see images:
       - Claude Code (free on the subscription): `claude -p` with only its Read tool
         switched on, run inside the screenshot folder, told to open each image.
       - Anthropic API (paid, only with a key and a daily budget): images sent inline.
     Groq is never used: it can't read images, and the screen may show private things.
  3. Return a short spoken answer.

Nothing is captured until you ask. Screenshots live in blink/data/screen/ and are
replaced on the next look. macOS must allow Python.app under
Privacy & Security -> Screen & System Audio Recording (see docs/PERMISSIONS.md).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from pathlib import Path
from typing import Awaitable, Callable

import httpx

from blink.brain.anthropic_api import API_URL, API_VERSION
from blink.brain.base import ProviderError, ProviderUnavailable, QuotaExceeded
from blink.brain.claude_code import ClaudeCodeProvider
from blink.config import Settings, settings as default_settings
from blink.cost.tracker import CostTracker, estimate_cost, get_tracker

log = logging.getLogger("blink.vision")

# Turns that ask about what's on the screen: any mention of "my screen" / "the monitor" /
# "my left display" ("can you view my screen?", "on my screen, what's this?"), plus "what am I looking at".
SCREEN_RE = re.compile(
    r"\b(?:my|the|this|these|that)\s+(?:(?:left|right|main|other|second|first|big|top|bottom|laptop|middle|"
    r"vertical|portrait)\s+)?(?:screens?|monitors?|displays?)\b"
    r"|\bwhat am i (?:looking at|seeing|viewing)\b",
    re.I,
)
# ...unless it's a command about the screen itself ("lock the screen", "snap Safari to the left monitor").
SCREEN_ACTION_RE = re.compile(
    r"^\W*(?:(?:hey\s+)?blink\W*)?(?:please\s+|can you\s+|could you\s+)?(?:open|launch|quit|close|move|snap|resize|"
    r"put|drag|send|maximi[sz]e|minimi[sz]e|take|lock|full ?screen|turn|set|dim|brighten|make|increase|decrease|"
    r"raise|lower|wake|sleep|mirror|share|record|switch)\b"
    r"|\b(?:screen ?shot|brightness|brighter|dimmer|full ?screen|screen ?saver|screen ?time|lock (?:my |the )?screen)\b",
    re.I,
)

MAX_DISPLAYS = 6

VISION_INSTRUCTIONS = """
# Looking at his screen
He asked about what is on his monitors. You have screenshots of every monitor, taken just now.
- Answer his question from what you see, out loud: 1-3 short sentences, plain spoken words, no markdown,
  no lists, no URLs read out character by character.
- If he asks you to read or summarise something long, give the gist.
- Refer to monitors only when it helps ("on your left monitor").
- If a screenshot shows only a desktop wallpaper and menu bar with no windows, macOS is probably blocking
  screen access: say so and tell him to switch on Python under Privacy and Security, Screen Recording.
"""


def is_screen_question(text: str) -> bool:
    return bool(SCREEN_RE.search(text)) and not SCREEN_ACTION_RE.search(text)


class ScreenCaptureError(Exception):
    """screencapture produced no images (usually the Screen Recording permission)."""


Runner = Callable[[list[str]], Awaitable[tuple[int, str]]]


async def _run(cmd: list[str]) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
    out, err = await asyncio.wait_for(proc.communicate(), 20)
    return proc.returncode or 0, (err or out).decode(errors="ignore").strip()


async def capture_screens(out_dir: Path, max_px: int = 1600, run: Runner = _run) -> list[Path]:
    """Capture every display now. Returns the image paths, one per monitor, main display first."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("screen-*"):
        old.unlink(missing_ok=True)
    raws = [out_dir / f"screen-{i}.png" for i in range(1, MAX_DISPLAYS + 1)]
    rc, err = await run(["screencapture", "-x", "-t", "png", *map(str, raws)])
    shots = [p for p in raws if p.exists() and p.stat().st_size > 0]
    if not shots:
        raise ScreenCaptureError(err or f"screencapture exited {rc}")
    images = []
    for png in shots:
        jpg = png.with_suffix(".jpg")
        rc, _ = await run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "75",
                           "-Z", str(max_px), str(png), "--out", str(jpg)])
        if rc == 0 and jpg.exists() and jpg.stat().st_size > 0:
            png.unlink(missing_ok=True)
            images.append(jpg)
        else:
            images.append(png)      # sending the full-size PNG still works, just slower
    return images


class ScreenVision:
    def __init__(self, cfg: Settings | None = None, tracker: CostTracker | None = None,
                 capture: Callable[[Path, int], Awaitable[list[Path]]] | None = None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.cfg = cfg or default_settings
        self._tracker = tracker
        self._capture = capture or capture_screens
        self._transport = transport
        self.claude_code = ClaudeCodeProvider(self.cfg, tracker)

    @property
    def tracker(self) -> CostTracker:
        return self._tracker or get_tracker()

    @property
    def shots_dir(self) -> Path:
        return self.cfg.data_dir / "screen"

    def api_available(self) -> bool:
        return bool(self.cfg.anthropic_api_key) and self.cfg.daily_budget_usd > 0

    def order(self) -> list[str]:
        seq = ["anthropic_api", "claude_code"] if self.cfg.brain == "anthropic_api" else ["claude_code", "anthropic_api"]
        ok = {"claude_code": self.claude_code.available(), "anthropic_api": self.api_available()}
        return [p for p in seq if ok[p]]

    async def answer(self, question: str, persona: str) -> tuple[str, str | None]:
        """Look at the screens and answer. Returns (spoken reply, provider name or None)."""
        try:
            images = await self._capture(self.shots_dir, self.cfg.screen_vision_max_px)
        except Exception as e:
            log.warning("screen capture failed: %s", e)
            return ("I can't see your screen, sir. macOS needs to allow Python under Privacy and Security, "
                    "Screen and System Audio Recording.", None)
        system = persona + "\n" + VISION_INSTRUCTIONS
        order = self.order()
        if not order:
            return ("I've nothing that can see images right now, sir. Claude Code isn't available "
                    "and the paid API is off.", None)
        last_err: Exception | None = None
        for name in order:
            try:
                ask = self._ask_claude_code if name == "claude_code" else self._ask_api
                reply = (await ask(system, question, images)).strip()
                if reply:
                    return reply, name
            except (ProviderError, TimeoutError, OSError) as e:
                log.warning("screen vision via %s failed: %s", name, e)
                last_err = e
        log.error("screen vision gave up: %s", last_err)
        return "I had a look but couldn't make sense of it just now, sir. Try me again in a moment.", None

    # ------------------------------------------------------------------ Claude Code
    async def _ask_claude_code(self, system: str, question: str, images: list[Path]) -> str:
        cc = self.claude_code
        cc._check_quota()
        model = self.cfg.screen_vision_model or self.cfg.claude_code_model
        args = [
            cc._bin() or "claude", "-p", "--output-format", "json", "--no-session-persistence",
            "--strict-mcp-config", "--disable-slash-commands", "--setting-sources", "",
            "--model", model, "--system-prompt", system,
            "--tools", "Read", "--allowedTools", "Read",
        ]
        listing = "\n".join(f"- Monitor {i}: {p}" for i, p in enumerate(images, 1))
        prompt = (f"Screenshots of Chad's {len(images)} monitor(s), taken just now:\n{listing}\n\n"
                  "Open every screenshot with the Read tool first. Then answer what he said:\n"
                  f"\"{question}\"\n\n"
                  "Your reply is read aloud: plain spoken sentences only, no markdown, bullets or headings.")
        try:
            proc = await asyncio.create_subprocess_exec(
                *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=str(images[0].parent), limit=4 * 1024 * 1024)
        except (FileNotFoundError, PermissionError) as e:
            raise ProviderUnavailable(f"Could not start Claude Code: {e}") from e
        try:
            out, err = await asyncio.wait_for(proc.communicate(prompt.encode()), self.cfg.claude_code_timeout_s)
        except TimeoutError:
            proc.kill()
            raise ProviderError("Claude Code timed out reading the screen")
        lines = out.decode(errors="ignore").strip().splitlines()
        try:
            obj = json.loads(lines[-1])
        except (json.JSONDecodeError, IndexError):
            raise ProviderError(f"Claude Code screen read failed: {err.decode(errors='ignore')[:300]}")
        u = obj.get("usage") or {}
        self.tracker.log("claude_code", model, "llm",
                         u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
                         + u.get("cache_creation_input_tokens", 0), u.get("output_tokens", 0), cost=0.0)
        if obj.get("is_error"):
            msg = str(obj.get("result") or obj.get("subtype") or "unknown error")
            raise (QuotaExceeded if "limit" in msg.lower() else ProviderError)(f"Claude Code: {msg[:300]}")
        return obj.get("result") or ""

    # ------------------------------------------------------------------ Anthropic API
    async def _ask_api(self, system: str, question: str, images: list[Path]) -> str:
        model = self.cfg.anthropic_smart_model
        if not self.tracker.can_spend(estimate_cost("anthropic_api", model, 1700 * len(images) + 1500, 300)):
            raise QuotaExceeded("Daily budget (BLINK_DAILY_BUDGET_USD) would be exceeded")
        content: list[dict] = []
        for i, p in enumerate(images, 1):
            media = "image/jpeg" if p.suffix == ".jpg" else "image/png"
            content.append({"type": "text", "text": f"Monitor {i}:"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": media,
                                                        "data": base64.b64encode(p.read_bytes()).decode()}})
        content.append({"type": "text", "text": f"He said: \"{question}\"\n\nYour reply is read aloud: plain "
                                                "spoken sentences only, no markdown, bullets or headings."})
        body = {"model": model, "max_tokens": 400, "system": system,
                "messages": [{"role": "user", "content": content}]}
        headers = {"x-api-key": self.cfg.anthropic_api_key, "anthropic-version": API_VERSION,
                   "content-type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=5.0), transport=self._transport) as client:
                resp = await client.post(API_URL, headers=headers, json=body)
        except httpx.HTTPError as e:
            raise ProviderError(f"Anthropic network error: {e}") from e
        if resp.status_code == 429:
            raise QuotaExceeded("Anthropic rate limit")
        if resp.status_code in (401, 403):
            raise ProviderUnavailable("Anthropic rejected the API key")
        if resp.status_code >= 400:
            raise ProviderError(f"Anthropic HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        u = data.get("usage") or {}
        self.tracker.log("anthropic_api", model, "llm", u.get("input_tokens", 0), u.get("output_tokens", 0))
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


def register_screen_tool(reg, vision: "ScreenVision", persona: Callable[[], str]) -> None:
    """Give the brain a look_at_screen tool, for screen questions the trigger phrases miss."""
    from blink.tools.registry import tool

    @tool("look_at_screen",
          "Look at Chad's monitors right now (screenshots of every display) and answer his question about "
          "what's on them. Use for ANY question about his screen, monitors, an open window, code, an error, "
          "a page or anything he is looking at. You CAN see his screen with this tool.",
          {"question": {"type": "string", "description": "His question, in his words"}},
          required=["question"], category="core", private=True,
          timeout=vision.cfg.claude_code_timeout_s + 30, reg=reg)
    async def look_at_screen(question: str):
        reply, provider = await vision.answer(question, persona())
        return {"answer": reply, "seen_by": provider or "nothing (capture or vision failed)"}
