"""
Small helpers for talking to macOS: run a command, run AppleScript.
Tests replace `runner` to capture commands instead of executing them.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass


TIMED_OUT = 124             # CmdResult.code when a command was stopped for taking too long


@dataclass
class CmdResult:
    code: int
    out: str
    err: str

    @property
    def ok(self) -> bool:
        return self.code == 0


async def _default_runner(args: list[str], timeout: float = 15.0, input_text: str | None = None) -> CmdResult:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE if input_text is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as e:
        return CmdResult(127, "", str(e))
    try:
        out, err = await asyncio.wait_for(proc.communicate(input_text.encode() if input_text is not None else None),
                                          timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return CmdResult(TIMED_OUT, "", "timed out")
    return CmdResult(proc.returncode or 0, out.decode(errors="ignore").strip(), err.decode(errors="ignore").strip())


runner = _default_runner


async def run(args: list[str], timeout: float = 15.0, input_text: str | None = None) -> CmdResult:
    return await runner(args, timeout, input_text)


async def osascript(script: str, timeout: float = 15.0) -> CmdResult:
    return await run(["osascript", "-e", script], timeout)


def q(s: str) -> str:
    """Quote a value for safe use inside an AppleScript string literal."""
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def permission_hint(err: str) -> str:
    e = err.lower()
    if "not allowed assistive" in e or "-1719" in e or "-25211" in e:
        return "macOS needs Accessibility permission for this (System Settings → Privacy & Security → Accessibility)."
    if "not authorized" in e or "-1743" in e:
        return "macOS needs Automation permission for this (System Settings → Privacy & Security → Automation)."
    return ""
