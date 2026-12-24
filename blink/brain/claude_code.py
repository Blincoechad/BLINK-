"""
Claude Code — FREE on Chad's existing Claude subscription.

BLINK shells out to headless Claude Code (`claude -p`) in two ways:

1. Chat (`stream`): built-in Claude Code tools disabled, MCP servers / settings /
   slash commands skipped so each call is small and fast (~1.5 s). BLINK's own tools
   are described in the system prompt; the model asks for one with a
   <tool_call>{...}</tool_call> tag, which we parse and hide from speech.

2. Developer jobs (`run_dev_task`): Claude Code's file and shell tools are switched
   on inside one project folder so it can scaffold projects and make multi-file changes.

Claude Code prints a `rate_limit_event` with the subscription's utilisation; we store
it so "how much quota do I have left?" can report it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
from pathlib import Path
from typing import AsyncIterator

from blink import net
from blink.brain.base import (BrainEvent, BrainProvider, Offline, ProviderError, ProviderUnavailable, QuotaExceeded,
                              approx_tokens, messages_as_transcript, parse_text_tool_calls, tools_as_text)
from blink.config import Settings, settings as default_settings
from blink.cost.tracker import CostTracker, get_tracker

log = logging.getLogger("blink.brain.claude_code")

TAG = "<tool_call>"
END_TAG = "</tool_call>"

PATIENT_FIRST_TOKEN_S = 25      # how long to wait for the first word when no other brain could take over
OFFLINE_CHECK_AFTER_S = 0.6     # still nothing by now: check for a network, in the background

# Tools Claude Code may use (without prompting) during developer jobs.
DEV_ALLOWED_TOOLS = [
    "Read", "Edit", "Write", "Glob", "Grep",
    "Bash(npm *)", "Bash(npx *)", "Bash(node *)", "Bash(python3 *)", "Bash(pip *)",
    "Bash(mkdir *)", "Bash(ls *)", "Bash(cat *)", "Bash(git status*)", "Bash(git diff*)",
    "Bash(git add *)", "Bash(git init*)", "Bash(git log*)",
]


class ToolTagFilter:
    """
    Streams text through, but holds back anything that might be a <tool_call> tag so
    BLINK never speaks raw JSON. Call `feed()` per delta and `flush()` at the end.
    """

    def __init__(self) -> None:
        self.buf = ""
        self.raw = ""

    def feed(self, text: str) -> str:
        self.raw += text
        self.buf += text
        out = ""
        while self.buf:
            i = self.buf.find("<")
            if i == -1:
                out, self.buf = out + self.buf, ""
                break
            out, self.buf = out + self.buf[:i], self.buf[i:]
            if self.buf.startswith(TAG):
                end = self.buf.find(END_TAG)
                if end == -1:
                    break  # wait for the rest of the tag
                self.buf = self.buf[end + len(END_TAG):]
                continue
            if TAG.startswith(self.buf):
                break  # could still become "<tool_call>" — wait for more text
            out, self.buf = out + self.buf[0], self.buf[1:]
        return out

    def flush(self) -> str:
        rest = "" if self.buf.startswith(TAG) else self.buf
        self.buf = ""
        return rest


class ClaudeCodeProvider(BrainProvider):
    name = "claude_code"
    can_be_patient = True       # stream() takes `patient`

    def __init__(self, cfg: Settings | None = None, tracker: CostTracker | None = None) -> None:
        self.cfg = cfg or default_settings
        self._tracker = tracker

    @property
    def tracker(self) -> CostTracker:
        return self._tracker or get_tracker()

    def _bin(self) -> str | None:
        p = Path(self.cfg.claude_code_path).expanduser()
        if p.is_absolute() and p.exists():
            return str(p)
        return shutil.which(self.cfg.claude_code_path) or (str(Path.home() / ".local/bin/claude")
                                                           if (Path.home() / ".local/bin/claude").exists() else None)

    def available(self) -> bool:
        return self._bin() is not None

    def base_args(self, system: str, model: str) -> list[str]:
        return [
            self._bin() or "claude", "-p",
            "--output-format", "stream-json", "--verbose", "--include-partial-messages",
            "--no-session-persistence",
            "--strict-mcp-config", "--disable-slash-commands", "--setting-sources", "",
            "--model", model,
            "--system-prompt", system,
        ]

    def _check_quota(self) -> None:
        q = self.tracker.quota("claude_code")
        if q["day_pct"] >= 1.0:
            raise QuotaExceeded("BLINK's daily Claude Code soft limit reached")
        sub = q.get("subscription") or {}
        if sub.get("status") == "rejected":
            raise QuotaExceeded("Claude subscription limit reached")

    def _handle_meta_line(self, obj: dict) -> None:
        if obj.get("type") == "rate_limit_event":
            info = obj.get("rate_limit_info", {})
            windows = info.get("unifiedWindows", {})
            self.tracker.set_meta("claude_code_rate_limit", {
                "status": info.get("status"),
                "five_hour": (windows.get("five_hour") or {}).get("utilization"),
                "seven_day": (windows.get("seven_day") or {}).get("utilization"),
                "resets_at": info.get("resetsAt"),
            })
            if info.get("status") == "rejected":
                raise QuotaExceeded("Claude subscription limit reached")

    async def stream(self, system: str, messages: list[dict], tools: list[dict] | None = None,
                     fast: bool = False, patient: bool = False) -> AsyncIterator[BrainEvent]:
        """`patient`: nobody can take over (e.g. private data), so a slow start beats no answer."""
        if not self.available():
            raise ProviderUnavailable("Claude Code CLI not found (set CLAUDE_CODE_PATH)")
        self._check_quota()

        model = self.cfg.claude_code_fast_model if fast else self.cfg.claude_code_model
        full_system = system
        if tools:
            full_system += "\n\n# Tools\n" + tools_as_text(tools)
        prompt = (
            "Conversation so far:\n" + messages_as_transcript(messages) +
            "\n\nWrite BLINK's next reply only (no 'BLINK:' prefix)."
        )

        args = self.base_args(full_system, model) + ["--tools", ""]
        try:
            proc = await asyncio.create_subprocess_exec(
                *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=str(self.cfg.data_dir), limit=4 * 1024 * 1024,
            )
        except (FileNotFoundError, PermissionError) as e:
            raise ProviderUnavailable(f"Could not start Claude Code: {e}") from e

        proc.stdin.write(prompt.encode())
        await proc.stdin.drain()
        proc.stdin.close()

        filt = ToolTagFilter()
        usage = {"input_tokens": 0, "output_tokens": 0}
        got_result_error = None
        actual_model = model            # "sonnet" until Claude Code says which one that is
        loop = asyncio.get_running_loop()
        overall_deadline = loop.time() + self.cfg.claude_code_timeout_s
        first_wait = self.cfg.claude_code_first_token_timeout_s
        if patient and first_wait > 0:
            first_wait = max(first_wait, PATIENT_FIRST_TOKEN_S)
        offline_watch = asyncio.create_task(self._stop_if_offline(proc))
        started_output = False
        try:
            # Until Claude starts writing, wait at most CLAUDE_CODE_FIRST_TOKEN_TIMEOUT_S, so a stuck
            # or rate-limited Claude Code hands over to the next brain quickly instead of after 2 minutes.
            async with asyncio.timeout_at(min(overall_deadline, loop.time() + first_wait) if first_wait > 0
                                       else overall_deadline) as deadline:
                async for raw in proc.stdout:
                    line = raw.decode(errors="ignore").strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    self._handle_meta_line(obj)
                    if obj.get("type") == "system" and obj.get("model"):
                        actual_model = obj["model"]
                    if obj.get("type") == "stream_event":
                        ev = obj.get("event", {})
                        if not started_output and ev.get("type") == "content_block_delta":
                            started_output = True
                            offline_watch.cancel()
                            deadline.reschedule(overall_deadline)
                        if ev.get("type") == "content_block_delta" and ev.get("delta", {}).get("type") == "text_delta":
                            text = filt.feed(ev["delta"]["text"])
                            if text:
                                yield BrainEvent("text", text=text)
                    elif obj.get("type") == "result":
                        u = obj.get("usage") or {}
                        usage = {
                            "input_tokens": u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                            + u.get("cache_read_input_tokens", 0),
                            "output_tokens": u.get("output_tokens", 0),
                        }
                        if obj.get("is_error"):
                            got_result_error = obj.get("result") or obj.get("subtype") or "unknown error"
        except TimeoutError as e:
            proc.kill()
            raise ProviderError("Claude Code timed out" + ("" if started_output else
                                                         " before it started answering")) from e
        finally:
            went_offline = offline_watch.done() and not offline_watch.cancelled() and offline_watch.result()
            offline_watch.cancel()
            if proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except TimeoutError:
                    proc.kill()
        if went_offline:
            raise Offline("the Mac is offline")

        tail = filt.flush()
        if tail:
            yield BrainEvent("text", text=tail)

        self.tracker.log("claude_code", model, "llm",
                         usage["input_tokens"] or approx_tokens(full_system + prompt), usage["output_tokens"], cost=0.0)

        if got_result_error:
            msg = str(got_result_error)
            if "limit" in msg.lower():
                raise QuotaExceeded(msg)
            raise ProviderError(f"Claude Code error: {msg[:300]}")
        if proc.returncode not in (0, None):
            err = (await proc.stderr.read()).decode(errors="ignore")[:300]
            if not filt.raw:
                raise ProviderError(f"Claude Code exited {proc.returncode}: {err}")

        _, calls = parse_text_tool_calls(filt.raw)
        for c in calls[:1]:  # one tool per reply keeps the loop predictable
            yield BrainEvent("tool_call", tool_call=c)
        yield BrainEvent("done", usage=usage, model=actual_model)

    @staticmethod
    async def _stop_if_offline(proc: asyncio.subprocess.Process) -> bool:
        """
        Runs beside a turn that hasn't answered yet, so a normal turn never waits for it. Offline, Claude
        Code would retry until the timeout: end it instead. Two checks, in case Wi-Fi is just reconnecting.
        """
        await asyncio.sleep(OFFLINE_CHECK_AFTER_S)
        if not await net.is_offline():
            return False
        await asyncio.sleep(0.5)
        if not await net.is_offline() or proc.returncode is not None:
            return False
        proc.kill()
        return True

    # ------------------------------------------------------------------ dev jobs
    async def run_dev_task(self, instruction: str, cwd: Path | str) -> str:
        """
        Hand a developer job (scaffold a project, multi-file change) to Claude Code with its
        file tools enabled, scoped to `cwd`. Returns Claude Code's final summary text.
        """
        if not self.available():
            raise ProviderUnavailable("Claude Code CLI not found")
        self._check_quota()
        cwd = Path(cwd).expanduser()
        cwd.mkdir(parents=True, exist_ok=True)
        system = (
            "You are a senior developer working for BLINK, a voice assistant. Do the job completely inside the "
            "current folder. Never delete files outside it, never push to a remote. When done, reply with ONE or TWO "
            "plain spoken sentences summarising what you did (no markdown)."
        )
        args = [
            self._bin(), "-p", "--output-format", "json", "--no-session-persistence",
            "--strict-mcp-config", "--disable-slash-commands", "--setting-sources", "",
            "--model", self.cfg.claude_code_model, "--append-system-prompt", system,
            "--permission-mode", "acceptEdits", "--allowedTools", *DEV_ALLOWED_TOOLS,
        ]
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, cwd=str(cwd),
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(instruction.encode()), self.cfg.claude_code_dev_timeout_s)
        except TimeoutError:
            proc.kill()
            return "The build ran past my time limit, sir. It may be partly done."
        try:
            obj = json.loads(out.decode(errors="ignore").strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            raise ProviderError(f"Claude Code dev job failed: {err.decode(errors='ignore')[:300]}")
        u = obj.get("usage") or {}
        self.tracker.log("claude_code", self.cfg.claude_code_model, "llm",
                         u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0), u.get("output_tokens", 0), cost=0.0)
        return (obj.get("result") or "Done, sir.").strip()
