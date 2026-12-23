"""
Tool registry — the heart of BLINK.

Every tool has:
  name, description, JSON-schema parameters,
  risk: "safe" (runs immediately) or "confirm" (BLINK reads it back and waits for a spoken yes),
  private: True if its result contains Chad's private data (email bodies, texts, contacts, memories)
           — private results are never sent to Groq,
  readback(args) -> the sentence spoken before a confirm tool runs,
  confirm_if(args) -> optional: decide at call time whether this call needs confirming
                      (e.g. quitting an app only if it has unsaved work),
  available() -> optional: False hides the tool from the model (e.g. Gmail before Google is set up).

Register a tool with the decorator:

    @tool("open_app", "Open a Mac app by name.", {"app": {"type": "string"}}, required=["app"])
    async def open_app(app: str): ...

Every execution is appended to blink/logs/actions.log.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from blink.config import settings

log = logging.getLogger("blink.tools")

ACTIONS_LOG = settings.logs_dir / "actions.log"


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    func: Callable[..., Any]
    risk: str = "safe"                       # "safe" | "confirm"
    private: bool = False
    readback: Callable[[dict], str] | None = None
    confirm_if: Callable[[dict], Any] | None = None
    available: Callable[[], bool] | None = None
    category: str = "general"
    timeout: float = 30.0
    log_args: Callable[[dict], dict] | None = None   # what logs and traces may record about the arguments
    start_line: str = ""          # said aloud as the tool starts (slow tools: "Working the screen now")
    speaks_result: bool = False   # its result's "spoken" line ends the turn (no extra brain round)

    def safe_args(self, args: dict) -> dict:
        if self.log_args:
            try:
                return self.log_args(args or {})
            except Exception:
                return {"redacted": True}
        return args

    def schema(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": self.parameters}}

    def is_available(self) -> bool:
        try:
            return self.available() if self.available else True
        except Exception:
            return False

    async def needs_confirmation(self, args: dict) -> bool:
        if self.risk == "confirm":
            return True
        if self.confirm_if:
            r = self.confirm_if(args)
            return bool(await r) if inspect.isawaitable(r) else bool(r)
        return False

    def readback_text(self, args: dict) -> str:
        if self.readback:
            try:
                return self.readback(args)
            except Exception:
                pass
        pretty = ", ".join(f"{k} {v}" for k, v in args.items())
        return f"I'm about to run {self.name.replace('_', ' ')} with {pretty}. Shall I proceed, sir?"


@dataclass
class ToolOutcome:
    name: str
    ok: bool
    content: str                     # what the model sees (JSON or text)
    spoken: str = ""                 # optional short line BLINK can say directly
    private: bool = False
    data: Any = None


class ToolRegistry:
    def __init__(self) -> None:
        self.tools: dict[str, Tool] = {}

    def register(self, t: Tool) -> Tool:
        self.tools[t.name] = t
        return t

    def get(self, name: str) -> Tool | None:
        return self.tools.get(name)

    def schemas(self, names: list[str] | None = None) -> list[dict]:
        return [t.schema() for n, t in self.tools.items() if t.is_available() and (names is None or n in names)]

    def names(self) -> list[str]:
        return [n for n, t in self.tools.items() if t.is_available()]

    async def execute(self, name: str, args: dict | None, confirmed: bool = False) -> ToolOutcome:
        """Run a tool and log it. `confirmed` records that Chad said yes to a confirm tool."""
        args = args or {}
        t = self.tools.get(name)
        if t is None:
            return ToolOutcome(name, False, json.dumps({"error": f"unknown tool {name}"}))
        if not t.is_available():
            return ToolOutcome(name, False, json.dumps({"error": f"{name} isn't set up yet"}),
                               spoken=f"{name.replace('_', ' ').capitalize()} isn't set up yet, sir.")
        started = time.time()
        try:
            result = t.func(**args)
            if inspect.isawaitable(result):
                result = await asyncio.wait_for(result, t.timeout)
            ok = not (isinstance(result, dict) and result.get("error"))
        except TypeError as e:
            result, ok = {"error": f"bad arguments: {e}"}, False
        except asyncio.TimeoutError:
            result, ok = {"error": "timed out"}, False
        except Exception as e:  # tools must never crash BLINK
            log.exception("tool %s failed", name)
            result, ok = {"error": str(e)}, False

        spoken = result.pop("spoken", "") if isinstance(result, dict) else ""
        content = result if isinstance(result, str) else json.dumps(result, default=str)
        _log_action(name, t.safe_args(args), t.risk, confirmed, ok, content, time.time() - started)
        return ToolOutcome(name, ok, content[:6000], spoken=spoken, private=t.private,
                           data=result)


def _log_action(name: str, args: dict, risk: str, confirmed: bool, ok: bool, content: str, secs: float) -> None:
    try:
        ACTIONS_LOG.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "tool": name, "args": args, "risk": risk,
            "confirmed": confirmed, "ok": ok, "secs": round(secs, 2), "result": content[:300],
        }
        with open(ACTIONS_LOG, "a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except OSError:
        pass


registry = ToolRegistry()


def tool(name: str, description: str, params: dict | None = None, required: list[str] | None = None,
         risk: str = "safe", private: bool = False, readback: Callable[[dict], str] | None = None,
         confirm_if: Callable[[dict], Any] | None = None, available: Callable[[], bool] | None = None,
         category: str = "general", timeout: float = 30.0, reg: ToolRegistry | None = None,
         log_args: Callable[[dict], dict] | None = None, start_line: str = "", speaks_result: bool = False):
    """Decorator that registers a function as a BLINK tool."""
    def wrap(fn):
        (reg or registry).register(Tool(
            name=name, description=description,
            parameters={"type": "object", "properties": params or {}, "required": required or []},
            func=fn, risk=risk, private=private, readback=readback, confirm_if=confirm_if,
            available=available, category=category, timeout=timeout, log_args=log_args,
            start_line=start_line, speaks_result=speaks_result,
        ))
        return fn
    return wrap


def load_all_tools() -> ToolRegistry:
    """Import every tool module so their @tool decorators run."""
    import importlib
    for mod in ("info", "system_mac", "files", "developer", "phone", "google", "github_tools", "my_apps",
                "smarthome", "memory_tools", "blink_tools", "screen_control"):
        try:
            importlib.import_module(f"blink.tools.{mod}")
        except ModuleNotFoundError as e:
            if e.name and e.name.startswith("blink.tools"):
                continue
            log.warning("tool module %s skipped: %s", mod, e)
        except Exception as e:
            log.warning("tool module %s failed to load: %s", mod, e)
    return registry


# ---------------------------------------------------------------------------
# Background notifications: tools that finish later (a long Claude Code build)
# call `await notify("...")`; main.py points this at BLINK's spoken alerts.
# ---------------------------------------------------------------------------
_notifier: Callable[[str], Any] | None = None


def set_notifier(fn: Callable[[str], Any] | None) -> None:
    global _notifier
    _notifier = fn


async def notify(text: str) -> None:
    if _notifier is None:
        log.info("notify (no listener): %s", text)
        return
    r = _notifier(text)
    if inspect.isawaitable(r):
        await r
