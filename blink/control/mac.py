"""
Screen control, part 1: the eyes.

Reads the front window's accessibility tree into a short numbered list the model can act on:

    [4] AXButton "Week" @ (812, 96) 64x24  press
    [9] AXTextField "To:" value="" @ (310, 140) 400x22  focused
    [12] AXTextField (secure) "Password" @ ...       <- value never read

Everything goes through a `Backend`, so tests use a fake tree and never touch the real Mac.
`MacBackend` is the real one (pyobjc ApplicationServices). Positions are global screen points,
top-left origin of the main display: the same space mouse events use, so pressing or clicking an
element needs no conversion (screenshots do; that's Phase 2).

    python -m blink.control.mac --check                 # permissions for the app running this
    python -m blink.control.mac --inspect --delay 3     # front window, after 3 s to switch apps
    python -m blink.control.mac --inspect --app Calculator
    scripts/inspect_as_blink.sh Calculator              # same, run as BLINK's LaunchAgent Python

No clicking or typing happens in this file yet.
"""
from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass, field
from collections import deque
from typing import Any, Protocol

# Roles worth listing. Containers (groups, scroll areas, split groups) are walked but not listed.
ACTIONABLE_ROLES = {
    "AXButton", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXComboBox",
    "AXTextField", "AXTextArea", "AXSearchField", "AXSlider", "AXIncrementor", "AXLink", "AXMenuItem",
    "AXMenuBarItem", "AXDisclosureTriangle", "AXTab", "AXSegment", "AXCell", "AXRow", "AXColorWell",
    "AXDateField", "AXStepper", "AXToolbarButton",
}
TEXT_ROLES = {"AXStaticText", "AXHeading"}
TYPABLE_ROLES = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXDateField"}
SECURE_SUBROLES = {"AXSecureTextField"}

ATTRS = ["AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue", "AXPlaceholderValue", "AXHelp",
         "AXIdentifier", "AXEnabled", "AXFocused", "AXSelected", "AXPosition", "AXSize"]


@dataclass
class Limits:
    max_depth: int = 25
    max_elements: int = 120        # listed elements (walking continues a little past for context)
    max_visited: int = 2500        # raw nodes touched, whatever their role
    max_seconds: float = 2.0
    max_text: int = 80             # characters of any label or value


@dataclass
class Element:
    index: int
    role: str
    subrole: str = ""
    label: str = ""
    value: str = ""
    position: tuple[float, float] | None = None    # global points, top-left
    size: tuple[float, float] | None = None
    actions: list[str] = field(default_factory=list)
    enabled: bool = True
    focused: bool = False
    selected: bool = False
    secure: bool = False
    ref: Any = None                # backend handle, never shown to the model

    @property
    def center(self) -> tuple[float, float] | None:
        if not self.position or not self.size:
            return None
        return (self.position[0] + self.size[0] / 2, self.position[1] + self.size[1] / 2)

    @property
    def typable(self) -> bool:
        return self.role in TYPABLE_ROLES and not self.secure

    def line(self) -> str:
        parts = [f"[{self.index}] {self.role}"]
        if self.secure:
            parts.append("(secure)")
        if self.label:
            parts.append(_quote(self.label))
        if self.value and not self.secure:
            parts.append(f"value={_quote(self.value)}")
        if self.position and self.size:
            parts.append(f"@ ({self.position[0]:.0f}, {self.position[1]:.0f}) {self.size[0]:.0f}x{self.size[1]:.0f}")
        flags = []
        if "AXPress" in self.actions:
            flags.append("press")
        if not self.enabled:
            flags.append("disabled")
        if self.focused:
            flags.append("focused")
        if self.selected:
            flags.append("selected")
        if flags:
            parts.append(" " + " ".join(flags))
        return " ".join(parts)


@dataclass
class AppInfo:
    pid: int
    name: str
    bundle_id: str = ""


@dataclass
class WindowSnapshot:
    app: AppInfo | None
    window_title: str = ""
    elements: list[Element] = field(default_factory=list)
    truncated: str = ""            # why the walk stopped early, if it did
    error: str = ""
    seconds: float = 0.0

    def text(self) -> str:
        if self.error:
            return f"(can't read the window: {self.error})"
        head = f"App: {self.app.name if self.app else '?'}"
        if self.window_title:
            head += f" | Window: {_quote(self.window_title)}"
        lines = [head] + [e.line() for e in self.elements]
        if not self.elements:
            lines.append("(no readable elements: this app exposes little to accessibility; a screenshot may help)")
        if self.truncated:
            lines.append(f"(list cut short: {self.truncated})")
        return "\n".join(lines)


class Backend(Protocol):
    """What the reader needs from macOS. MacBackend is real; tests pass a fake."""

    def trusted(self, prompt: bool = False) -> bool: ...
    def focused_app(self) -> AppInfo | None: ...
    def app_by_name(self, name: str) -> AppInfo | None: ...
    def window(self, app: AppInfo) -> Any: ...                     # the app's focused/main window
    def attrs(self, el: Any, names: list[str]) -> dict[str, Any]: ...
    def children(self, el: Any) -> list[Any]: ...
    def actions(self, el: Any) -> list[str]: ...


# ---------------------------------------------------------------------------- reader (pure)
def read_window(backend: Backend, app: AppInfo | None = None, limits: Limits | None = None,
                clock=time.monotonic) -> WindowSnapshot:
    """Walk the front (or given) app's window and number the useful elements."""
    lim = limits or Limits()
    started = clock()
    if not backend.trusted():
        return WindowSnapshot(None, error="Accessibility permission is off for the app running BLINK")
    app = app or backend.focused_app()
    if app is None:
        return WindowSnapshot(None, error="no app is in front")
    win = backend.window(app)
    if win is None:
        return WindowSnapshot(app, error=f"{app.name} has no open window")
    snap = WindowSnapshot(app, window_title=_text(backend.attrs(win, ["AXTitle"]).get("AXTitle"), lim.max_text))

    # Breadth-first, so shallow controls (toolbar, tabs, main buttons) are listed before a long sidebar
    # list can use up the budget. The final list is sorted top-to-bottom, left-to-right.
    queue: deque[tuple[Any, int]] = deque([(win, 0)])
    visited = 0
    while queue:
        if clock() - started > lim.max_seconds:
            snap.truncated = f"took over {lim.max_seconds:.1f} s"
            break
        if len(snap.elements) >= lim.max_elements:
            snap.truncated = f"over {lim.max_elements} elements"
            break
        if visited >= lim.max_visited:
            snap.truncated = f"over {lim.max_visited} nodes"
            break
        el, depth = queue.popleft()
        visited += 1
        a = backend.attrs(el, ATTRS)
        role = str(a.get("AXRole") or "")
        subrole = str(a.get("AXSubrole") or "")
        secure = subrole in SECURE_SUBROLES
        label = _label(a, lim.max_text)
        if el is not win and _listable(role, label, a):
            value = "" if secure else _text(a.get("AXValue"), lim.max_text)
            if value and _label_is_identifier(a, label):
                label = ""                      # "calendarlist-title-field:iCloud" says less than the value
            if role in TEXT_ROLES and not label:
                label, value = value, ""
            snap.elements.append(Element(
                index=len(snap.elements) + 1, role=role, subrole=subrole, label=label, value=value,
                position=_pair(a.get("AXPosition")), size=_pair(a.get("AXSize")),
                actions=backend.actions(el) if role in ACTIONABLE_ROLES else [],
                enabled=a.get("AXEnabled") is not False, focused=bool(a.get("AXFocused")),
                selected=bool(a.get("AXSelected")), secure=secure, ref=el))
        if depth < lim.max_depth:
            for kid in backend.children(el):
                queue.append((kid, depth + 1))
        elif backend.children(el):
            snap.truncated = snap.truncated or f"deeper than {lim.max_depth} levels"
    snap.elements.sort(key=lambda e: (round(e.position[1] / 8) if e.position else 1e9,
                                      e.position[0] if e.position else 0))
    for i, e in enumerate(snap.elements, 1):
        e.index = i
    snap.seconds = round(clock() - started, 3)
    return snap


def _label_is_identifier(a: dict, label: str) -> bool:
    return bool(label) and label == _text(a.get("AXIdentifier"), 10_000)[: len(label)] and not any(
        _text(a.get(k), 10_000) for k in ("AXTitle", "AXDescription", "AXPlaceholderValue", "AXHelp"))


# Table rows and cells are only worth listing when they carry their own label (their text is listed anyway).
QUIET_ROLES = {"AXRow", "AXCell"}


def _listable(role: str, label: str, a: dict) -> bool:
    if role in QUIET_ROLES and not label:
        return False
    if role in ACTIONABLE_ROLES:
        size = _pair(a.get("AXSize"))
        return not (size and (size[0] <= 0 or size[1] <= 0))       # skip invisible zero-size items
    if role in TEXT_ROLES:
        return bool(label or _text(a.get("AXValue"), 80))
    return False


WINDOW_BUTTON_SUBROLES = {"AXCloseButton", "AXMinimizeButton", "AXZoomButton", "AXFullScreenButton"}


def _label(a: dict, n: int) -> str:
    subrole = str(a.get("AXSubrole") or "")
    if subrole in WINDOW_BUTTON_SUBROLES:
        return SUBROLE_LABELS[subrole]
    for key in ("AXTitle", "AXDescription", "AXPlaceholderValue", "AXHelp", "AXIdentifier"):
        t = _text(a.get(key), n)
        if t:
            return t
    return SUBROLE_LABELS.get(str(a.get("AXSubrole") or ""), "")


def _text(v: Any, n: int) -> str:
    if v is None or isinstance(v, (bool, list, tuple, dict)):
        return ""
    s = " ".join(str(v).translate(_INVISIBLE).split())
    return s if len(s) <= n else s[: n - 1] + "…"


# Direction marks and zero-width characters apps put inside labels (Calculator's display has them).
_INVISIBLE = {c: None for c in (0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
                                0x2066, 0x2067, 0x2068, 0x2069, 0xFEFF)}

# Unlabeled controls that a subrole names well enough.
SUBROLE_LABELS = {"AXCloseButton": "close window", "AXMinimizeButton": "minimize window",
                  "AXZoomButton": "zoom window", "AXFullScreenButton": "full screen", "AXToolbarButton": "toolbar",
                  "AXSearchField": "search", "AXSortButton": "sort", "AXIncrementArrow": "increment",
                  "AXDecrementArrow": "decrement"}


def _pair(v: Any) -> tuple[float, float] | None:
    if v is None:
        return None
    try:
        a, b = v
        return float(a), float(b)
    except (TypeError, ValueError):
        return None


def _quote(s: str) -> str:
    return '"' + s.replace('"', "'") + '"'


# ---------------------------------------------------------------------------- real macOS
class MacBackend:
    """pyobjc ApplicationServices. Needs Accessibility for the app that runs BLINK (Python.app)."""

    MESSAGING_TIMEOUT = 0.5   # seconds a frozen app may stall one accessibility call

    def __init__(self) -> None:
        import ApplicationServices as AX   # imported here so tests and non-Mac code never load it
        self.AX = AX

    def trusted(self, prompt: bool = False) -> bool:
        AX = self.AX
        if prompt:
            return bool(AX.AXIsProcessTrustedWithOptions({AX.kAXTrustedCheckOptionPrompt: True}))
        return bool(AX.AXIsProcessTrusted())

    def _app_info(self, pid: int) -> AppInfo:
        name, bundle = f"pid {pid}", ""
        try:
            from AppKit import NSRunningApplication
            ra = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if ra is not None:
                name = str(ra.localizedName() or name)
                bundle = str(ra.bundleIdentifier() or "")
        except Exception:
            pass
        return AppInfo(pid, name, bundle)

    def focused_app(self) -> AppInfo | None:
        # Ask the accessibility system (stays current without an AppKit run loop, unlike NSWorkspace).
        AX = self.AX
        system = AX.AXUIElementCreateSystemWide()
        err, app_el = AX.AXUIElementCopyAttributeValue(system, "AXFocusedApplication", None)
        if err != AX.kAXErrorSuccess or app_el is None:
            return None
        err, pid = AX.AXUIElementGetPid(app_el, None)
        return self._app_info(pid) if err == AX.kAXErrorSuccess else None

    def app_by_name(self, name: str) -> AppInfo | None:
        from AppKit import NSWorkspace
        want = name.lower().removesuffix(".app")
        for ra in NSWorkspace.sharedWorkspace().runningApplications():
            if str(ra.localizedName() or "").lower() == want:
                return AppInfo(int(ra.processIdentifier()), str(ra.localizedName()), str(ra.bundleIdentifier() or ""))
        return None

    def window(self, app: AppInfo) -> Any:
        AX = self.AX
        app_el = AX.AXUIElementCreateApplication(app.pid)
        AX.AXUIElementSetMessagingTimeout(app_el, self.MESSAGING_TIMEOUT)
        for attr in ("AXFocusedWindow", "AXMainWindow"):
            err, win = AX.AXUIElementCopyAttributeValue(app_el, attr, None)
            if err == AX.kAXErrorSuccess and win is not None:
                return win
        err, wins = AX.AXUIElementCopyAttributeValue(app_el, "AXWindows", None)
        return wins[0] if err == AX.kAXErrorSuccess and wins else None

    def attrs(self, el: Any, names: list[str]) -> dict[str, Any]:
        AX = self.AX
        err, values = AX.AXUIElementCopyMultipleAttributeValues(el, names, 0, None)
        if err != AX.kAXErrorSuccess or values is None:
            return {}
        out = {}
        for name, v in zip(names, values):
            if v is None or _is_ax_error(v):
                continue
            if name in ("AXPosition", "AXSize"):
                v = self._unpack(v, name)
            elif name == "AXValue" and not isinstance(v, (str, int, float)):
                v = None                       # attributed strings, element refs, ranges: not useful
            out[name] = v
        return out

    def _unpack(self, v: Any, name: str) -> tuple[float, float] | None:
        AX = self.AX
        kind = AX.kAXValueCGPointType if name == "AXPosition" else AX.kAXValueCGSizeType
        try:
            ok, s = AX.AXValueGetValue(v, kind, None)
        except Exception:
            return None
        if not ok:
            return None
        return (s.x, s.y) if name == "AXPosition" else (s.width, s.height)

    def children(self, el: Any) -> list[Any]:
        AX = self.AX
        err, kids = AX.AXUIElementCopyAttributeValue(el, "AXChildren", None)
        return list(kids) if err == AX.kAXErrorSuccess and kids else []

    def actions(self, el: Any) -> list[str]:
        AX = self.AX
        err, names = AX.AXUIElementCopyActionNames(el, None)
        return [str(n) for n in names] if err == AX.kAXErrorSuccess and names else []


def _is_ax_error(v: Any) -> bool:
    # CopyMultipleAttributeValues puts an AXValue of type kAXValueAXErrorType where an attribute is missing.
    try:
        import ApplicationServices as AX
        return AX.AXValueGetType(v) == AX.kAXValueAXErrorType
    except Exception:
        return False


# ---------------------------------------------------------------------------- permissions
def permission_report(backend: Backend | None = None) -> dict[str, bool | None]:
    """Which permissions the app running this process has. None = couldn't tell."""
    backend = backend or MacBackend()
    report: dict[str, bool | None] = {"accessibility": backend.trusted()}
    try:
        import Quartz
        report["screen_recording"] = bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:
        report["screen_recording"] = None
    return report


def responsible_app_hint() -> str:
    """Name the app macOS checks permissions for, so instructions point at the right one."""
    if sys.stdin is not None and sys.stdin.isatty():
        return "your terminal app (Terminal, iTerm or VS Code), because you ran this from a terminal"
    return f"Python.app ({sys.base_prefix}/Resources/Python.app), as for BLINK's LaunchAgent"


# ---------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m blink.control.mac", description="BLINK screen control: eyes only.")
    ap.add_argument("--check", action="store_true", help="show permissions for the app running this")
    ap.add_argument("--inspect", action="store_true", help="print the front window's elements")
    ap.add_argument("--app", help="read this running app's window instead of the front one")
    ap.add_argument("--delay", type=float, default=0.0, help="seconds to wait first (time to switch apps)")
    ap.add_argument("--prompt", action="store_true", help="ask macOS to show the Accessibility prompt")
    args = ap.parse_args(argv)
    if not (args.check or args.inspect):
        args.check = True

    backend = MacBackend()
    if args.prompt:
        backend.trusted(prompt=True)
    report = permission_report(backend)
    print("Permissions for", responsible_app_hint())
    for k, v in report.items():
        print(f"  {k.replace('_', ' '):18} {'on' if v else 'OFF' if v is False else 'unknown'}")
    if not report["accessibility"]:
        print("\nAccessibility is off: System Settings > Privacy & Security > Accessibility > + > that app > on.")
        if args.inspect:
            return 2
    if args.inspect:
        if args.delay > 0:
            print(f"\nReading the front window in {args.delay:.0f} s: switch to the app now...", flush=True)
            time.sleep(args.delay)
        app = None
        if args.app:
            app = backend.app_by_name(args.app)
            if app is None:
                print(f"\n{args.app} isn't running.")
                return 3
        snap = read_window(backend, app)
        print()
        print(snap.text())
        print(f"\n({len(snap.elements)} elements in {snap.seconds:.2f} s)")
        return 0 if not snap.error else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
