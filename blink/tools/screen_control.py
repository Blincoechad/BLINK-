"""
operate_mac: BLINK operates a Mac app on screen (blink/control/). Off until SCREEN_CONTROL=on.

The brain should use the direct tools first (open_app, move_window, run_shortcut, find_and_open, ...);
this is for multi-step on-screen work none of them covers ("switch Calendar to week view").
"""
from __future__ import annotations

from blink.config import settings
from blink.tools.registry import tool

DESCRIPTION = (
    "Operate apps on Chad's Mac screen: look, click, type, scroll, read and check, until a small task is done. "
    "Use it whenever he asks you to do something ON the screen, even without naming an app: 'click the first "
    "result', 'scroll down', 'open the second link', 'type this into the box', 'switch Calendar to week view', "
    "'search Wikipedia in Chrome for X and read me the first line'. Pass his request as the goal, in his words, "
    "plus the app or site if he named one. It works in Safari and Chrome (it opens sites in a new tab itself) and "
    "most apps. Slow (several seconds): when a direct tool does the whole job (open_app, move_window, "
    "run_shortcut, find_and_open, or open_url when he ONLY wants a site opened), use that instead. "
    "Sends, deletes, purchases, downloads and installs pause for his spoken yes."
)


def _result(r) -> dict:
    if r.kind == "confirm":
        return {"confirm": {"question": r.question, "tool": "operate_mac_resume", "args": {},
                            "cancel_tool": "operate_mac_cancel", "private": bool(getattr(r, "private", False))}}
    if r.kind == "done":
        return {"done": r.text, "spoken": r.text}
    if r.kind in ("stopped", "refused"):
        return {"stopped": r.text, "spoken": r.text}
    return {"error": r.text, "spoken": r.text}


def _enabled() -> bool:
    return settings.screen_control


@tool("operate_mac", DESCRIPTION, {"goal": {"type": "string", "description": "What to do, in Chad's words"},
                                   "app": {"type": "string", "description": "The app or site, if he named one"}},
      required=["goal"], category="core", private=True, available=_enabled,
      timeout=settings.screen_control_max_seconds + 90,
      log_args=lambda a: {"goal_len": len(str(a.get("goal", "")))},
      start_line="Working the screen now, sir. Move the mouse to stop me.", speaks_result=True)
async def operate_mac(goal: str, app: str = ""):
    from blink.control import session
    if app and app.lower() not in goal.lower():
        goal = f"{goal} (in {app})"
    return _result(await session.operate(goal))


@tool("operate_mac_resume", "Continue a paused screen job after Chad said yes.", category="internal",
      risk="confirm", private=True, available=_enabled, timeout=settings.screen_control_max_seconds + 90,
      readback=lambda a: "Shall I carry on with the screen job, sir?", speaks_result=True)
async def operate_mac_resume():
    from blink.control import session
    return _result(await session.resume_current())


@tool("operate_mac_cancel", "Cancel a paused screen job.", category="internal", available=_enabled)
async def operate_mac_cancel():
    from blink.control import session
    await session.cancel_current("cancelled")
    return {"cancelled": True}
