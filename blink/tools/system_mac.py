"""
Mac system control: apps, windows, Shortcuts, volume, brightness, Do Not Disturb,
lock, screenshots, clipboard, URLs and files, sleep/restart.

Risky actions are `confirm`: quitting an app that has unsaved work, sleep, restart.
Most window commands need Accessibility permission for the app running BLINK.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from blink.tools import macos
from blink.tools.macos import TIMED_OUT, osascript, permission_hint, q, run
from blink.tools.registry import tool

# Apps that usually hold documents: quitting them asks first if we can't tell.
DOCUMENT_APPS = {"textedit", "pages", "numbers", "keynote", "microsoft word", "microsoft excel",
                 "microsoft powerpoint", "xcode", "visual studio code", "code", "photoshop", "adobe photoshop",
                 "illustrator", "final cut pro", "logic pro", "garageband", "figma", "preview", "notes"}
# Apps with nothing to save: no need to check.
NOTHING_TO_SAVE = {"spotify", "music", "podcasts", "tv", "system settings", "calculator", "weather", "clock", "stocks",
                   "maps", "app store", "activity monitor", "facetime", "find my", "dictionary"}
UNSAVED_CHECK_S = 1.0       # an app that can answer does so in ~0.2 s; the rest never would


def _fail(r, what: str) -> dict:
    hint = permission_hint(r.err)
    return {"error": f"couldn't {what}: {hint or r.err or 'unknown error'}"}


# ============================================================================ apps
@tool("open_app", "Open (launch) a Mac application by name, e.g. Safari, Spotify, Visual Studio Code.",
      {"app": {"type": "string"}}, required=["app"], category="mac")
async def open_app(app: str):
    from blink.control.safety import canonical_app_name
    app = canonical_app_name(app)          # "Settings" / "System Preferences" -> "System Settings"
    r = await run(["open", "-a", app])
    if not r.ok:
        return {"error": f"I couldn't find an app called {app}"}
    return {"opened": app, "spoken": f"Opening {app}."}


async def _has_unsaved(args: dict) -> bool:
    app = args.get("app", "")
    if args.get("force"):
        return True
    from blink.control.safety import canonical_app_name
    name = canonical_app_name(app).lower()
    if name in NOTHING_TO_SAVE:
        return False
    r = await osascript(f'tell application {q(app)} to count (every document whose modified is true)',
                        timeout=UNSAVED_CHECK_S)
    if r.ok and r.out.strip().isdigit():
        return int(r.out.strip()) > 0
    # No answer in time: it may have unsaved work, so ask. A clear "I have no documents" is fine to quit.
    return r.code == TIMED_OUT or name in DOCUMENT_APPS


@tool("quit_app", "Quit a running Mac application. Asks first if it may have unsaved work.",
      {"app": {"type": "string"}, "force": {"type": "boolean", "description": "force quit"}},
      required=["app"], category="mac", confirm_if=_has_unsaved,
      readback=lambda a: f"{a['app']} may have unsaved work. Quit it anyway, sir?")
async def quit_app(app: str, force: bool = False):
    if force:
        r = await run(["pkill", "-x", app])
    else:
        r = await osascript(f"tell application {q(app)} to quit")
    if not r.ok and not force:
        return _fail(r, f"quit {app}")
    return {"quit": app, "spoken": f"{app} is closed."}


@tool("focus_app", "Bring a running app to the front (switch to it).", {"app": {"type": "string"}},
      required=["app"], category="mac")
async def focus_app(app: str):
    r = await osascript(f"tell application {q(app)} to activate")
    return {"focused": app} if r.ok else _fail(r, f"switch to {app}")


@tool("list_running_apps", "List the apps currently running (visible ones).", category="mac")
async def list_running_apps():
    r = await osascript('tell application "System Events" to get name of every application process whose background only is false')
    if not r.ok:
        return _fail(r, "list apps")
    return {"apps": [a.strip() for a in r.out.split(",") if a.strip()]}


# ============================================================================ windows
async def _screen_size() -> tuple[int, int]:
    r = await osascript('tell application "Finder" to get bounds of window of desktop')
    try:
        _, _, w, h = [int(x.strip()) for x in r.out.split(",")]
        return w, h
    except ValueError:
        return 1792, 1120   # 16" MacBook Pro default scaled resolution


async def _front_or(app: str | None) -> str:
    if app:
        return app
    r = await osascript('tell application "System Events" to get name of first application process whose frontmost is true')
    return r.out.strip() or "Finder"


@tool("move_window", "Move/snap the front window of an app: left half, right half, top half, bottom half, center, "
                     "or maximize (fill the screen without full-screen mode).",
      {"position": {"type": "string", "enum": ["left", "right", "top", "bottom", "center", "maximize"]},
       "app": {"type": "string", "description": "app name; default is the frontmost app"}},
      required=["position"], category="mac")
async def move_window(position: str, app: str | None = None):
    app = await _front_or(app)
    w, h = await _screen_size()
    menu = 25
    frames = {
        "left": (0, menu, w // 2, h - menu), "right": (w // 2, menu, w // 2, h - menu),
        "top": (0, menu, w, (h - menu) // 2), "bottom": (0, menu + (h - menu) // 2, w, (h - menu) // 2),
        "maximize": (0, menu, w, h - menu), "center": (w // 6, menu + h // 8, w * 2 // 3, h * 2 // 3),
    }
    x, y, ww, hh = frames.get(position, frames["center"])
    script = (f'tell application "System Events" to tell process {q(app)}\n'
              f'set position of front window to {{{x}, {y}}}\nset size of front window to {{{ww}, {hh}}}\nend tell')
    r = await osascript(script)
    return {"moved": app, "position": position} if r.ok else _fail(r, "move the window")


@tool("resize_window", "Resize the front window of an app to a width and height in pixels.",
      {"width": {"type": "integer"}, "height": {"type": "integer"}, "app": {"type": "string"}},
      required=["width", "height"], category="mac")
async def resize_window(width: int, height: int, app: str | None = None):
    app = await _front_or(app)
    r = await osascript(f'tell application "System Events" to tell process {q(app)} to set size of front window to {{{int(width)}, {int(height)}}}')
    return {"resized": app} if r.ok else _fail(r, "resize the window")


@tool("minimize_window", "Minimise the front window of an app (default: frontmost app).", {"app": {"type": "string"}},
      category="mac")
async def minimize_window(app: str | None = None):
    app = await _front_or(app)
    r = await osascript(f'tell application "System Events" to tell process {q(app)} to set value of attribute "AXMinimized" of front window to true')
    return {"minimized": app} if r.ok else _fail(r, "minimise the window")


@tool("fullscreen_window", "Toggle full-screen mode for the front window of an app.", {"app": {"type": "string"}},
      category="mac")
async def fullscreen_window(app: str | None = None):
    app = await _front_or(app)
    script = (f'tell application "System Events" to tell process {q(app)}\n'
              'set v to value of attribute "AXFullScreen" of front window\n'
              'set value of attribute "AXFullScreen" of front window to not v\nend tell')
    r = await osascript(script)
    return {"toggled_fullscreen": app} if r.ok else _fail(r, "toggle full screen")


# ============================================================================ shortcuts
@tool("run_shortcut", "Run one of Chad's macOS Shortcuts by name, optionally with text input.",
      {"name": {"type": "string"}, "input": {"type": "string"}}, required=["name"], category="mac", timeout=60)
async def run_shortcut(name: str, input: str | None = None):
    args = ["shortcuts", "run", name]
    r = await run(args, timeout=55, input_text=input) if input else await run(args, timeout=55)
    if not r.ok:
        return {"error": f"shortcut '{name}' failed or doesn't exist: {r.err[:200]}"}
    return {"ran": name, "output": r.out[:1000]}


@tool("list_shortcuts", "List the names of Chad's macOS Shortcuts.", category="mac")
async def list_shortcuts():
    r = await run(["shortcuts", "list"])
    return {"shortcuts": r.out.splitlines()[:100]} if r.ok else {"error": r.err}


# ============================================================================ sound & screen
@tool("set_volume", "Set the Mac's output volume (0-100), or mute/unmute.",
      {"level": {"type": "integer", "minimum": 0, "maximum": 100}, "mute": {"type": "boolean"}}, category="mac")
async def set_volume(level: int | None = None, mute: bool | None = None):
    if mute is not None:
        r = await osascript(f"set volume output muted {'true' if mute else 'false'}")
        return {"muted": mute} if r.ok else _fail(r, "change mute")
    if level is None:
        r = await osascript("output volume of (get volume settings)")
        return {"volume": r.out}
    level = max(0, min(100, int(level)))
    r = await osascript(f"set volume output volume {level}")
    return {"volume": level, "spoken": f"Volume at {level}."} if r.ok else _fail(r, "set the volume")


@tool("set_brightness", "Set the display brightness (0-100).",
      {"level": {"type": "integer", "minimum": 0, "maximum": 100}}, required=["level"], category="mac")
async def set_brightness(level: int):
    level = max(0, min(100, int(level)))
    if shutil.which("brightness"):     # `brew install brightness` gives exact control
        r = await run(["brightness", f"{level / 100:.2f}"])
        if r.ok:
            return {"brightness": level}
    # Fallback: press the brightness keys (16 steps). Needs Accessibility permission.
    steps = round(level / 100 * 16)
    script = ('tell application "System Events"\n'
              'repeat 16 times\nkey code 145\nend repeat\n'
              f'repeat {steps} times\nkey code 144\nend repeat\nend tell')
    r = await osascript(script)
    return {"brightness": level, "method": "keys"} if r.ok else _fail(r, "set brightness")


@tool("do_not_disturb", "Turn Do Not Disturb (Focus) on or off. Uses Shortcuts named 'BLINK DND On' / 'BLINK DND Off'.",
      {"on": {"type": "boolean"}}, required=["on"], category="mac")
async def do_not_disturb(on: bool):
    name = "BLINK DND On" if on else "BLINK DND Off"
    r = await run(["shortcuts", "run", name], timeout=20)
    if not r.ok:
        return {"error": f"I need a Shortcut called '{name}' (Shortcuts app → New → 'Set Focus' → Do Not Disturb "
                         f"{'On' if on else 'Off'}). See docs/PERMISSIONS.md."}
    return {"do_not_disturb": on, "spoken": f"Do Not Disturb is {'on' if on else 'off'}."}


@tool("lock_screen", "Lock the Mac's screen now.", category="mac")
async def lock_screen():
    r = await osascript('tell application "System Events" to keystroke "q" using {control down, command down}')
    if not r.ok:
        r = await run(["pmset", "displaysleepnow"])
    return {"locked": True} if r.ok else _fail(r, "lock the screen")


@tool("take_screenshot", "Take a screenshot of the whole screen and save it to the Desktop.", category="mac")
async def take_screenshot():
    path = Path.home() / "Desktop" / f"BLINK Screenshot {time.strftime('%Y-%m-%d at %H.%M.%S')}.png"
    r = await run(["screencapture", "-x", str(path)])
    if not r.ok or not path.exists():
        return {"error": "screenshot failed — macOS may need Screen Recording permission for BLINK"}
    return {"saved": str(path), "spoken": "Screenshot's on your desktop, sir."}


# ============================================================================ clipboard
@tool("read_clipboard", "Read the current text on the clipboard.", category="mac", private=True)
async def read_clipboard():
    r = await run(["pbpaste"])
    return {"clipboard": r.out[:4000]}


@tool("write_clipboard", "Copy text to the clipboard.", {"text": {"type": "string"}}, required=["text"], category="mac")
async def write_clipboard(text: str):
    r = await run(["pbcopy"], input_text=text)
    return {"copied": True, "spoken": "Copied."} if r.ok else _fail(r, "copy")


# ============================================================================ open things
@tool("open_url", "Open a website in the default browser.", {"url": {"type": "string"}}, required=["url"], category="mac")
async def open_url(url: str):
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    r = await run(["open", url])
    return {"opened": url} if r.ok else _fail(r, "open the link")


@tool("open_file", "Open a file or folder by its exact full path (~ allowed), e.g. a path find_and_open returned. "
      "For a name Chad says ('open WebsiteBuild'), use find_and_open instead — don't guess paths.",
      {"path": {"type": "string"}}, required=["path"], category="mac")
async def open_file(path: str):
    p = Path(path).expanduser()
    if not p.exists():
        return {"error": f"{p} doesn't exist"}
    r = await run(["open", str(p)])
    return {"opened": str(p)} if r.ok else _fail(r, "open it")


# ============================================================================ power (confirm)
@tool("sleep_mac", "Put the Mac to sleep.", risk="confirm", category="mac",
      readback=lambda a: "Putting the Mac to sleep. Shall I, sir?")
async def sleep_mac():
    r = await run(["pmset", "sleepnow"])
    return {"sleeping": True, "spoken": "Goodnight, sir."} if r.ok else _fail(r, "sleep")


@tool("restart_mac", "Restart the Mac (apps will be asked to save).", risk="confirm", category="mac",
      readback=lambda a: "Restarting the Mac. Unsaved work may be lost. Shall I proceed, sir?")
async def restart_mac():
    r = await osascript('tell application "System Events" to restart')
    return {"restarting": True, "spoken": "Restarting. Back shortly."} if r.ok else _fail(r, "restart")


__all__ = ["macos"]
