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

    scripts/as_blink.sh --demo                          # Phase 2: 2 + 2 in Calculator

Part 2, the hands (MacSystem + MacController): press / click / type / keys / scroll / wait /
open_app / screenshot, each behind the checks in blink/control/safety.py and the stop monitor
in blink/control/stop.py.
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
LOCKED = "The screen is locked, so I won't touch anything. Unlock your Mac and ask again."
SECURE_INPUT = ("Refused: a password field is active somewhere (macOS Secure Input is on), so I won't type. "
                "Finish or close that password prompt, then ask again.")
ANSWER_POPUP = "Please answer the pop-up yourself."
PASSWORD_FIELD = "Refused: that's a password field. I never type into those; please type it yourself."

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
class Popup:
    """A browser's sheet or dialog in front of a page (a permission request, "Leave this page?"...)."""
    ref: Any
    text: str = ""                 # the words on it
    owner: Any = None              # the browser window it belongs to; None = can't tell
    url: str = ""                  # address of the page behind it; "" = can't tell


@dataclass
class WindowSnapshot:
    app: AppInfo | None
    window_title: str = ""
    url: str = ""                  # a browser page's real address (AXURL), when there is one
    popup: Popup | None = None     # set when this "window" is a browser pop-up over a page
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
        if self.url:
            head += f" | Page: {self.url[:200]}"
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
    wa = backend.attrs(win, ["AXTitle", "AXPosition", "AXSize"])
    snap = WindowSnapshot(app, window_title=_text(wa.get("AXTitle"), lim.max_text))
    view = _rect(wa)                  # only what's inside the window is visible; scrolled-away parts are skipped
    found: list[Element] = []
    budget = lim.max_elements * 6     # look past the cap so controls can be listed before plain text
    controls = 0

    # Breadth-first, so shallow controls (toolbar, tabs, main buttons) are listed before a long sidebar
    # list can use up the budget. The final list is sorted top-to-bottom, left-to-right.
    queue: deque[tuple[Any, int]] = deque([(win, 0)])
    menus = getattr(backend, "open_menus", None)
    for m in (menus(app) if menus else []):         # an open context menu or menu-bar menu lists first
        queue.appendleft((m, 1))
    visited = 0
    while queue:
        if clock() - started > lim.max_seconds:
            snap.truncated = f"took over {lim.max_seconds:.1f} s"
            break
        if controls >= lim.max_elements or len(found) >= budget:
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
        if el is not win and ((view and not _overlaps(_rect(a), view)) or _squashed(a)):
            continue                            # off screen (scrolled away): skip it and everything inside
        if role == "AXWebArea" and not snap.url:
            snap.url = _text(backend.attrs(el, ["AXURL"]).get("AXURL"), 2000)
        label = _label(a, lim.max_text)
        if el is not win and _listable(role, label, a):
            value = "" if secure else _text(a.get("AXValue"), lim.max_text)
            if value and _label_is_identifier(a, label):
                label = ""                      # "calendarlist-title-field:iCloud" says less than the value
            if role in TEXT_ROLES and not label:
                label, value = value, ""
            controls += role in ACTIONABLE_ROLES
            found.append(Element(
                index=len(found) + 1, role=role, subrole=subrole, label=label, value=value,
                position=_pair(a.get("AXPosition")), size=_pair(a.get("AXSize")),
                actions=backend.actions(el) if role in ACTIONABLE_ROLES else [],
                enabled=a.get("AXEnabled") is not False, focused=bool(a.get("AXFocused")),
                selected=bool(a.get("AXSelected")), secure=secure, ref=el))
        if depth < lim.max_depth:
            for kid in backend.children(el):
                queue.append((kid, depth + 1))
        elif backend.children(el):
            snap.truncated = snap.truncated or f"deeper than {lim.max_depth} levels"
    if len(found) > lim.max_elements:
        # Controls first (what can be pressed or typed in), then text, in the order they were found.
        found.sort(key=lambda e: 0 if e.role in ACTIONABLE_ROLES else 1)
        cut = len(found) - lim.max_elements
        found = found[: lim.max_elements]
        snap.truncated = (f"over {lim.max_elements} elements: {cut}+ more not shown, buttons, links and fields "
                          "first; scroll, or use read_text for the page's words")
    snap.elements = found
    snap.elements.sort(key=lambda e: (round(e.position[1] / 8) if e.position else 1e9,
                                      e.position[0] if e.position else 0))
    for i, e in enumerate(snap.elements, 1):
        e.index = i
    snap.popup = browser_popup(backend, app, win)
    if snap.popup and not snap.url:
        snap.url = _text(snap.popup.url, 2000)
    snap.seconds = round(clock() - started, 3)
    return snap


def _rect(a: dict) -> tuple[float, float, float, float] | None:
    pos, size = _pair(a.get("AXPosition")), _pair(a.get("AXSize"))
    if not pos or not size or size[0] <= 0 or size[1] <= 0:
        return None
    return (pos[0], pos[1], pos[0] + size[0], pos[1] + size[1])


def _squashed(a: dict) -> bool:
    """Chrome pins off-screen elements to the viewport edge with a 1-point height or width."""
    size = _pair(a.get("AXSize"))
    return bool(size) and 0 < min(size) <= 1.5


def _overlaps(r: tuple | None, view: tuple) -> bool:
    if r is None:
        return True                       # no frame (many containers): can't tell, so keep it
    return r[0] < view[2] and r[2] > view[0] and r[1] < view[3] and r[3] > view[1]


def read_text(backend: Backend, app: AppInfo | None = None, max_chars: int = 3000, max_visited: int = 6000,
              max_seconds: float = 3.0, clock=time.monotonic) -> tuple[str, str]:
    """
    The words on screen in reading order (depth-first = document order on a web page): the page's
    content area if there is one, else the window. Only what's visible. Returns (text, note).
    """
    app = app or backend.focused_app()
    win = backend.window(app) if app else None
    if win is None:
        return "", "no window"
    started = clock()
    view = _rect(backend.attrs(win, ["AXPosition", "AXSize"]))
    root, stack, seen = win, [win], 0
    while stack and seen < 400:                    # find the web content area, if any
        el = stack.pop(0)
        seen += 1
        if backend.attrs(el, ["AXRole"]).get("AXRole") == "AXWebArea":
            root = el
            break
        stack.extend(backend.children(el))
    out: list[str] = []
    size, visited, note = 0, 0, ""
    stack = [root]
    while stack:
        if size >= max_chars:
            note = f"cut at {max_chars} characters; scroll down for more"
            break
        if visited >= max_visited or clock() - started > max_seconds:
            note = "the page is large: this is the first part of what's visible"
            break
        el = stack.pop()
        visited += 1
        a = backend.attrs(el, ["AXRole", "AXSubrole", "AXValue", "AXTitle", "AXPosition", "AXSize"])
        if el is not root and ((view and not _overlaps(_rect(a), view)) or _squashed(a)):
            continue
        role = a.get("AXRole")
        if a.get("AXSubrole") in SECURE_SUBROLES:
            continue
        if role in ("AXStaticText", "AXHeading"):
            t = _text(a.get("AXValue") or a.get("AXTitle"), 2000)
            if t:
                out.append(t)
                size += len(t) + 1
        stack.extend(reversed(backend.children(el)))
    text = " ".join(out)
    if root is win and browser_popup(backend, app, win):
        note = (note + "; " if note else "") + "a pop-up is in front of the page: these are the pop-up's words"
    elif root is win and app is not None and app.name.lower() in (
            "safari", "google chrome", "chrome", "microsoft edge", "brave browser", "firefox", "arc"):
        note = (note + "; " if note else "") + "the page's content wasn't readable yet: wait a moment and read again"
    return text[:max_chars], note


def page_url(backend: Backend, app: AppInfo, max_nodes: int = 400) -> str:
    """A browser page's real address: AXURL on its web area, else the address bar's value. "" = unknown.
    With a pop-up in front, the address of the page behind it."""
    return page_place(backend, app, max_nodes)[0]


def page_place(backend: Backend, app: AppInfo, max_nodes: int = 400) -> tuple[str, Popup | None]:
    """(the page's address, the pop-up in front of it if there is one), from one look at the front window."""
    win = backend.window(app)
    if win is None:
        return "", None
    popup = browser_popup(backend, app, win, max_nodes)
    if popup is not None:
        return popup.url, popup
    return _url_in(backend, win, max_nodes), None


DIALOG_SUBROLES = {"AXDialog", "AXSystemDialog"}


def _is_popup(a: dict) -> bool:
    return a.get("AXRole") == "AXSheet" or (
        a.get("AXRole") == "AXWindow" and (a.get("AXSubrole") in DIALOG_SUBROLES or a.get("AXModal") is True))


def browser_popup(backend: Backend, app: AppInfo | None, win: Any, max_nodes: int = 400) -> Popup | None:
    """
    Is a browser's front "window" really a pop-up? Safari's permission sheet becomes the focused window
    and holds no page, so the address comes from the window it belongs to. None = an ordinary window
    (or a dialog that shows a page of its own, whose own address counts).
    """
    from blink.control.safety import is_browser
    if app is None or not is_browser(app.name) or not _is_popup(backend.attrs(win, ["AXRole", "AXSubrole", "AXModal"])):
        return None
    own = _url_in(backend, win, max_nodes, use_bar=False)      # a field called "address" in a pop-up isn't the address bar
    if own:
        return None
    owner = _popup_owner(backend, app, win)
    return Popup(win, _popup_text(backend, win), owner,
                 _url_in(backend, owner, max_nodes) if owner is not None else "")


def _popup_owner(backend: Backend, app: AppInfo, win: Any) -> Any:
    """The browser window a pop-up belongs to: its AXParent, then its AXWindow. Failing both, the app's main
    window, but only when it's the only ordinary window open. Anything less certain is None, never a guess."""
    same = getattr(backend, "same_element", lambda a, b: a == b)     # macOS hands out a new wrapper per read
    found = []
    for attr in ("AXParent", "AXWindow"):
        el = win
        for _ in range(4):                       # a sheet can sit on another sheet
            el = backend.attrs(el, [attr]).get(attr)
            if el is None:
                break
            a = backend.attrs(el, ["AXRole", "AXSubrole", "AXModal"])
            if a.get("AXRole") == "AXWindow" and not _is_popup(a):
                found.append(el)
                break
    if found:
        return found[0] if all(same(found[0], w) for w in found) else None     # they disagree: can't tell
    windows = getattr(backend, "windows", None)
    main = getattr(backend, "main_window", None)
    if windows is None or main is None:
        return None
    ordinary = [w for w in windows(app) if not _is_popup(backend.attrs(w, ["AXRole", "AXSubrole", "AXModal"]))]
    main_win = main(app)
    return main_win if len(ordinary) == 1 and main_win is not None and same(ordinary[0], main_win) else None


def _popup_text(backend: Backend, win: Any, max_nodes: int = 200) -> str:
    queue, seen, out = deque([win]), 0, []
    while queue and seen < max_nodes:
        el = queue.popleft()
        seen += 1
        a = backend.attrs(el, ["AXRole", "AXValue", "AXTitle"])
        if a.get("AXRole") in TEXT_ROLES:
            out.append(_text(a.get("AXValue") or a.get("AXTitle"), 300))
        queue.extend(backend.children(el))
    return _text(" ".join(t for t in out if t), 400)


def _url_in(backend: Backend, win: Any, max_nodes: int = 400, use_bar: bool = True) -> str:
    """The address shown inside one window: its web area's, else (use_bar) the address bar's."""
    queue, seen, bar = deque([win]), 0, ""
    while queue and seen < max_nodes:
        el = queue.popleft()
        seen += 1
        a = backend.attrs(el, ["AXRole", "AXURL", "AXIdentifier", "AXDescription", "AXValue"])
        if a.get("AXRole") == "AXWebArea" and a.get("AXURL"):
            return str(a["AXURL"])
        if use_bar and not bar and a.get("AXRole") in ("AXTextField", "AXComboBox"):
            ident = f"{a.get('AXIdentifier') or ''} {a.get('AXDescription') or ''}".lower()
            if "address" in ident or "web_browser_address" in ident:
                bar = str(a.get("AXValue") or "").strip()
        queue.extend(backend.children(el))
    if bar and " " not in bar and "." in bar:
        return bar if "://" in bar else "https://" + bar
    return ""


def settings_place(backend: Backend, app: AppInfo | None, max_nodes: int = 400) -> tuple[str, str]:
    """System Settings: (sidebar section, window title), e.g. ("Privacy & Security", "Accessibility").
    The section is the selected row of the sidebar; "" when it can't be read."""
    if app is None:
        return "", ""
    win = backend.window(app)
    if win is None:
        return "", ""
    title = str(backend.attrs(win, ["AXTitle"]).get("AXTitle") or "")
    queue, seen = [win], 0
    while queue and seen < max_nodes:
        el = queue.pop(0)
        seen += 1
        a = backend.attrs(el, ["AXRole", "AXDescription", "AXIdentifier"])
        if a.get("AXRole") == "AXOutline" and str(a.get("AXDescription") or "").lower() == "sidebar":
            rows = backend.attrs(el, ["AXSelectedRows"]).get("AXSelectedRows") or []
            return (_row_text(backend, rows[0]) if rows else ""), title
        queue.extend(backend.children(el))
    return "", title


def _row_text(backend: Backend, row: Any, depth: int = 0) -> str:
    a = backend.attrs(row, ["AXValue", "AXTitle", "AXDescription"])
    for k in ("AXValue", "AXTitle", "AXDescription"):
        if isinstance(a.get(k), str) and a[k].strip():
            return a[k].strip()
    if depth < 4:
        for c in backend.children(row):
            t = _row_text(backend, c, depth + 1)
            if t:
                return t
    return ""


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
        """
        The app in front. The accessibility query works from a terminal but fails (-25204) under
        launchd, so fall back to the owner of the topmost normal window (always current, no run loop
        needed), then to NSWorkspace.
        """
        AX = self.AX
        err, app_el = AX.AXUIElementCopyAttributeValue(AX.AXUIElementCreateSystemWide(), "AXFocusedApplication", None)
        if err == AX.kAXErrorSuccess and app_el is not None:
            err, pid = AX.AXUIElementGetPid(app_el, None)
            if err == AX.kAXErrorSuccess:
                return self._app_info(pid)
        try:
            import Quartz as Q
            wins = Q.CGWindowListCopyWindowInfo(
                Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements, Q.kCGNullWindowID) or []
            for w in wins:                       # front to back; layer 0 = normal app windows
                if w.get("kCGWindowLayer") == 0 and w.get("kCGWindowOwnerPID"):
                    return self._app_info(int(w["kCGWindowOwnerPID"]))
        except Exception:
            pass
        try:
            from AppKit import NSWorkspace
            ra = NSWorkspace.sharedWorkspace().frontmostApplication()
            return self._app_info(int(ra.processIdentifier())) if ra is not None else None
        except Exception:
            return None

    def app_by_name(self, name: str) -> AppInfo | None:
        from AppKit import NSWorkspace
        want = name.lower().removesuffix(".app")
        for ra in NSWorkspace.sharedWorkspace().runningApplications():
            if str(ra.localizedName() or "").lower() == want:
                return AppInfo(int(ra.processIdentifier()), str(ra.localizedName()), str(ra.bundleIdentifier() or ""))
        return None

    # Chrome, Edge, Brave (and Electron apps) build their accessibility tree only when asked.
    CHROMIUM_BUNDLES = {"com.google.Chrome", "com.google.Chrome.canary", "com.microsoft.edgemac", "com.brave.Browser",
                        "com.vivaldi.Vivaldi", "com.operasoftware.Opera", "company.thebrowser.Browser",
                        "org.chromium.Chromium"}

    def _wake_accessibility(self, app: AppInfo, app_el: Any) -> None:
        done = self.__dict__.setdefault("_woken", set())
        if app.pid in done or app.bundle_id not in self.CHROMIUM_BUNDLES:
            return
        AX = self.AX
        done.add(app.pid)
        if AX.AXUIElementSetAttributeValue(app_el, "AXManualAccessibility", True) != AX.kAXErrorSuccess:
            AX.AXUIElementSetAttributeValue(app_el, "AXEnhancedUserInterface", True)
        # It builds the tree asynchronously: wait (up to 2 s) until a web page shows up in it.
        for _ in range(20):
            time.sleep(0.1)
            err, win = AX.AXUIElementCopyAttributeValue(app_el, "AXFocusedWindow", None)
            if err == AX.kAXErrorSuccess and win is not None and self._has_web_area(win):
                break

    def _has_web_area(self, win: Any, max_nodes: int = 300) -> bool:
        queue, seen = deque([win]), 0
        while queue and seen < max_nodes:
            el = queue.popleft()
            seen += 1
            if self.attrs(el, ["AXRole"]).get("AXRole") == "AXWebArea":
                return True
            queue.extend(self.children(el))
        return False

    def window(self, app: AppInfo) -> Any:
        AX = self.AX
        app_el = AX.AXUIElementCreateApplication(app.pid)
        AX.AXUIElementSetMessagingTimeout(app_el, self.MESSAGING_TIMEOUT)
        self._wake_accessibility(app, app_el)
        for attr in ("AXFocusedWindow", "AXMainWindow"):
            err, win = AX.AXUIElementCopyAttributeValue(app_el, attr, None)
            if err == AX.kAXErrorSuccess and win is not None:
                return win
        err, wins = AX.AXUIElementCopyAttributeValue(app_el, "AXWindows", None)
        return wins[0] if err == AX.kAXErrorSuccess and wins else None

    def main_window(self, app: AppInfo) -> Any:
        AX = self.AX
        err, win = AX.AXUIElementCopyAttributeValue(AX.AXUIElementCreateApplication(app.pid), "AXMainWindow", None)
        return win if err == AX.kAXErrorSuccess else None

    def windows(self, app: AppInfo) -> list[Any]:
        AX = self.AX
        err, wins = AX.AXUIElementCopyAttributeValue(AX.AXUIElementCreateApplication(app.pid), "AXWindows", None)
        return list(wins) if err == AX.kAXErrorSuccess and wins else []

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
            elif name == "AXURL":
                v = str(v.absoluteString()) if hasattr(v, "absoluteString") else str(v)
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

    def open_menus(self, app: AppInfo) -> list[Any]:
        """Menus open right now (a context menu, or a menu pulled down from the menu bar)."""
        AX = self.AX
        app_el = AX.AXUIElementCreateApplication(app.pid)
        AX.AXUIElementSetMessagingTimeout(app_el, self.MESSAGING_TIMEOUT)
        out = []
        for kid in self.children(app_el):
            if self.attrs(kid, ["AXRole"]).get("AXRole") == "AXMenu":
                out.append(kid)
        err, bar = AX.AXUIElementCopyAttributeValue(app_el, "AXMenuBar", None)
        if err == AX.kAXErrorSuccess and bar is not None:
            for item in self.children(bar):
                if self.attrs(item, ["AXSelected"]).get("AXSelected"):
                    out.extend(k for k in self.children(item) if self.attrs(k, ["AXRole"]).get("AXRole") == "AXMenu")
        return out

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


# ---------------------------------------------------------------------------- displays & coordinates
@dataclass
class Display:
    index: int                     # 1-based, the number `screencapture -D` uses (same order as Quartz)
    x: float                       # bounds in global points; secondary monitors can have negative origins
    y: float
    w: float
    h: float
    pixel_w: int = 0               # physical pixels (2x the points on Retina)
    pixel_h: int = 0
    main: bool = False

    def contains(self, x: float, y: float) -> bool:
        return self.x <= x < self.x + self.w and self.y <= y < self.y + self.h


@dataclass
class Shot:
    """A screenshot of one display, possibly scaled down: width/height are the image's pixels."""
    display: Display
    path: Any
    width: int
    height: int


def image_to_screen(shot: Shot, px: float, py: float) -> tuple[float, float]:
    """
    A point in a screenshot (image pixels, as the model sees it) -> global screen points for mouse events.

    The image may be scaled down from the display's physical pixels, the display may be Retina
    (2 pixels per point) or not, and it may sit left of or above the main display (negative origin).
    Mapping image pixels proportionally onto the display's bounds in points handles all of these at once.
    """
    if not (0 <= px <= shot.width and 0 <= py <= shot.height):
        raise ValueError(f"({px:.0f}, {py:.0f}) is outside the {shot.width}x{shot.height} screenshot")
    d = shot.display
    x = d.x + px * d.w / shot.width
    y = d.y + py * d.h / shot.height
    # The far edge belongs to the next display: stay inside this one.
    return min(x, d.x + d.w - 1), min(y, d.y + d.h - 1)


def screen_to_image(shot: Shot, x: float, y: float) -> tuple[float, float]:
    """Global points -> screenshot pixels (for drawing where an element is)."""
    d = shot.display
    return (x - d.x) * shot.width / d.w, (y - d.y) * shot.height / d.h


def display_at(displays: list[Display], x: float, y: float) -> Display | None:
    return next((d for d in displays if d.contains(x, y)), None)


# ---------------------------------------------------------------------------- keys
KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
    "forwarddelete": 117, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
    "f11": 103, "f12": 111,
}
MODIFIERS = {"cmd": "cmd", "command": "cmd", "⌘": "cmd", "shift": "shift", "⇧": "shift", "option": "alt",
             "opt": "alt", "alt": "alt", "⌥": "alt", "ctrl": "ctrl", "control": "ctrl", "⌃": "ctrl", "fn": "fn"}


@dataclass
class KeyCombo:
    key: str
    modifiers: tuple[str, ...] = ()

    def __str__(self) -> str:
        return "+".join([*self.modifiers, self.key])


def parse_keys(spec: str) -> list[KeyCombo]:
    """'cmd+shift+n' -> one combo; 'cmd+a, delete' or 'down down return' -> several, pressed in order."""
    combos = []
    for chunk in spec.replace(",", " ").split():
        parts = [p for p in chunk.lower().split("+") if p]
        if not parts:
            continue
        *mods, key = parts
        bad = [m for m in mods if m not in MODIFIERS]
        if bad:
            raise ValueError(f"unknown modifier {bad[0]!r}")
        if key not in KEYCODES:
            raise ValueError(f"unknown key {key!r}")
        order = ("ctrl", "alt", "shift", "cmd", "fn")
        canon = tuple(sorted({MODIFIERS[m] for m in mods}, key=order.index))
        combos.append(KeyCombo("escape" if key == "esc" else "return" if key == "enter" else key, canon))
    if not combos:
        raise ValueError("no keys given")
    return combos


# ---------------------------------------------------------------------------- real hands
OUR_EVENT_TAG = 0x424C4E4B   # "BLNK": stamped on every event BLINK posts (event source user data)

# Processes whose on-screen windows mean a system dialog is up (password prompts, permission
# requests, alerts). While one shows, BLINK doesn't type, press keys or click.
SYSTEM_DIALOG_OWNERS = {
    "securityagent", "usernotificationcenter", "coreservicesuiagent", "coreautha", "universalaccessauthwarn",
    "tccd", "authenticationservicesagent", "localauthenticationremoteservice", "screensaverengine",
    "corelocationagent", "bluetoothuiserver", "nbagent", "softwareupdatenotificationmanager", "loginwindow",
}
# (Apps such as Keychain Access or Passwords aren't dialogs: an open window of theirs doesn't stop work
# elsewhere. They're blocked by safety.Policy whenever they are the app in front.)
PASSWORD_PROMPT_OWNERS = {"securityagent", "coreautha", "localauthenticationremoteservice",
                          "authenticationservicesagent"}
DIALOG_KINDS = {
    "usernotificationcenter": "a system alert", "coreservicesuiagent": "macOS's \"are you sure you want to open "
    "this?\" check", "universalaccessauthwarn": "an Accessibility permission request",
    "tccd": "a privacy permission request", "corelocationagent": "a Location Services request",
    "bluetoothuiserver": "a Bluetooth pop-up", "softwareupdatenotificationmanager": "a Software Update pop-up",
    "screensaverengine": "the screen saver", "loginwindow": "the macOS login window", "nbagent": "a system pop-up",
}


def describe_dialog(owner: str, title: str = "") -> str:
    """What to tell Chad about a system pop-up: which app it belongs to, and what to do."""
    o = (owner or "").lower()
    named = f' ("{title}")' if title else ""
    if o in PASSWORD_PROMPT_OWNERS:
        return (f"macOS is asking for your password or Touch ID{named}, from {owner}. I never type your Mac "
                "password, so please finish that step yourself, then say yes and I'll carry on")
    kind = DIALOG_KINDS.get(o, "a system pop-up")
    return (f"{kind[0].upper() + kind[1:]} from {owner}{named} is in the way. Please deal with it, "
            "then say yes and I'll carry on")


class MacSystem(MacBackend):
    """MacBackend plus real input: mouse, keyboard, scroll, displays, screenshots, lock state."""

    def __init__(self) -> None:
        super().__init__()
        import Quartz
        self.Q = Quartz

    # ---- displays / screen state
    def displays(self) -> list[Display]:
        Q = self.Q
        err, ids, n = Q.CGGetActiveDisplayList(16, None, None)
        out = []
        for i, d in enumerate(ids[:n], 1):
            b = Q.CGDisplayBounds(d)
            mode = Q.CGDisplayCopyDisplayMode(d)
            out.append(Display(i, b.origin.x, b.origin.y, b.size.width, b.size.height,
                               int(Q.CGDisplayModeGetPixelWidth(mode)) if mode else 0,
                               int(Q.CGDisplayModeGetPixelHeight(mode)) if mode else 0,
                               bool(Q.CGDisplayIsMain(d))))
        return out

    def screen_locked(self) -> bool:
        info = self.Q.CGSessionCopyCurrentDictionary() or {}
        return bool(info.get("CGSSessionScreenIsLocked", False))

    def secure_input_on(self) -> bool:
        """macOS Secure Input (on while any password field has focus, anywhere)."""
        try:
            import ctypes
            carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
            return bool(carbon.IsSecureEventInputEnabled())
        except Exception:
            return False

    def mouse_position(self) -> tuple[float, float]:
        loc = self.Q.CGEventGetLocation(self.Q.CGEventCreate(None))
        return (loc.x, loc.y)

    def app_at(self, x: float, y: float) -> AppInfo | None:
        AX = self.AX
        err, el = AX.AXUIElementCopyElementAtPosition(AX.AXUIElementCreateSystemWide(), x, y, None)
        if err != AX.kAXErrorSuccess or el is None:
            return None
        err, pid = AX.AXUIElementGetPid(el, None)
        return self._app_info(pid) if err == AX.kAXErrorSuccess else None

    def is_frontmost(self, app: AppInfo) -> bool | None:
        """Does this app have keyboard focus? (per-app query: works under launchd). None = unknown."""
        AX = self.AX
        el = AX.AXUIElementCreateApplication(app.pid)
        AX.AXUIElementSetMessagingTimeout(el, self.MESSAGING_TIMEOUT)
        err, v = AX.AXUIElementCopyAttributeValue(el, "AXFrontmost", None)
        return bool(v) if err == AX.kAXErrorSuccess else None

    def system_dialog(self) -> str:
        """Name of the process showing a system dialog right now, or ""."""
        Q = self.Q
        wins = Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly, Q.kCGNullWindowID) or []
        for w in wins:
            owner = str(w.get("kCGWindowOwnerName") or "")
            # Background windows (loginwindow, Window Server) sit at hugely negative levels: ignore them.
            if owner.lower() in SYSTEM_DIALOG_OWNERS and int(w.get("kCGWindowLayer", 0)) >= 0:
                return owner
        return ""

    def dialog_title(self, owner: str) -> str:
        """The window name of the system dialog from `owner` (needs Screen Recording; "" if unreadable)."""
        Q = self.Q
        for w in Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly, Q.kCGNullWindowID) or []:
            if str(w.get("kCGWindowOwnerName") or "") == owner and int(w.get("kCGWindowLayer", 0)) >= 0:
                name = str(w.get("kCGWindowName") or "").strip()
                if name:
                    return name[:80]
        return ""

    def same_element(self, a: Any, b: Any) -> bool:
        return a is not None and b is not None and a == b      # CFEqual on accessibility elements

    def focused_element(self, app: AppInfo) -> Any:
        AX = self.AX
        app_el = AX.AXUIElementCreateApplication(app.pid)
        AX.AXUIElementSetMessagingTimeout(app_el, self.MESSAGING_TIMEOUT)
        err, el = AX.AXUIElementCopyAttributeValue(app_el, "AXFocusedUIElement", None)
        return el if err == AX.kAXErrorSuccess else None

    # ---- accessibility actions
    def press(self, el: Any) -> bool:
        return self.AX.AXUIElementPerformAction(el, "AXPress") == self.AX.kAXErrorSuccess

    def focus(self, el: Any) -> bool:
        return self.AX.AXUIElementSetAttributeValue(el, "AXFocused", True) == self.AX.kAXErrorSuccess

    def alive(self, el: Any) -> bool:
        return bool(self.attrs(el, ["AXRole"]))

    def raise_app(self, app: AppInfo) -> None:
        from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication
        ra = NSRunningApplication.runningApplicationWithProcessIdentifier_(app.pid)
        if ra is not None:
            ra.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)

    # ---- raw input (every event is stamped as ours)
    def _post(self, ev: Any, pid: int | None = None) -> None:
        """Post an event stamped as ours. With a pid, keys go to that process only, never to whatever
        else might have focus; without one (mouse events), it goes through the system as usual."""
        Q = self.Q
        Q.CGEventSetIntegerValueField(ev, Q.kCGEventSourceUserData, OUR_EVENT_TAG)
        if pid is not None and hasattr(Q, "CGEventPostToPid"):
            Q.CGEventPostToPid(pid, ev)
        else:
            Q.CGEventPost(Q.kCGHIDEventTap, ev)

    def move_mouse(self, x: float, y: float) -> None:
        Q = self.Q
        self._post(Q.CGEventCreateMouseEvent(None, Q.kCGEventMouseMoved, (x, y), Q.kCGMouseButtonLeft))

    def click(self, x: float, y: float, count: int = 1) -> None:
        Q = self.Q
        self.move_mouse(x, y)
        time.sleep(0.03)
        for n in range(1, count + 1):
            for kind in (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp):
                ev = Q.CGEventCreateMouseEvent(None, kind, (x, y), Q.kCGMouseButtonLeft)
                Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventClickState, n)
                self._post(ev)
            time.sleep(0.04)

    def scroll(self, dy: int, dx: int = 0) -> None:
        Q = self.Q
        self._post(Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitLine, 2, dy, dx))

    def key(self, combo: KeyCombo, pid: int | None = None) -> None:
        Q = self.Q
        flags = 0
        for m in combo.modifiers:
            flags |= {"cmd": Q.kCGEventFlagMaskCommand, "shift": Q.kCGEventFlagMaskShift,
                      "alt": Q.kCGEventFlagMaskAlternate, "ctrl": Q.kCGEventFlagMaskControl,
                      "fn": Q.kCGEventFlagMaskSecondaryFn}[m]
        code = KEYCODES[combo.key]
        for down in (True, False):
            ev = Q.CGEventCreateKeyboardEvent(None, code, down)
            Q.CGEventSetFlags(ev, flags)
            self._post(ev, pid)
        time.sleep(0.02)

    def type_unicode(self, text: str, pid: int | None = None) -> None:
        Q = self.Q
        for line_no, line in enumerate(text.split("\n")):
            if line_no:
                self.key(KeyCombo("return"), pid)
            for i in range(0, len(line), 16):          # macOS takes at most ~20 characters per event
                chunk = line[i:i + 16]
                for down in (True, False):
                    ev = Q.CGEventCreateKeyboardEvent(None, 0, down)
                    Q.CGEventKeyboardSetUnicodeString(ev, len(chunk.encode("utf-16-le")) // 2, chunk)
                    self._post(ev, pid)
                time.sleep(0.01)

    # ---- apps & screenshots
    def open_url(self, url: str, browser: str) -> bool:
        import subprocess
        return subprocess.run(["open", "-a", browser, url], capture_output=True, timeout=15).returncode == 0

    def open_app(self, name: str) -> bool:
        import subprocess
        return subprocess.run(["open", "-a", name], capture_output=True, timeout=15).returncode == 0

    def screenshot(self, display: Display, out_dir: Any, max_px: int = 1600) -> Shot:
        import subprocess
        from pathlib import Path
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        png, jpg = out / f"control-{display.index}.png", out / f"control-{display.index}.jpg"
        for f in (png, jpg):
            f.unlink(missing_ok=True)
        r = subprocess.run(["screencapture", "-x", "-D", str(display.index), str(png)], capture_output=True,
                           text=True, timeout=15)
        if not png.exists() or png.stat().st_size == 0:
            raise RuntimeError(r.stderr.strip() or "screencapture made no image (Screen Recording permission?)")
        subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "75", "-Z", str(max_px), str(png),
                        "--out", str(jpg)], capture_output=True, timeout=15)
        path = jpg if jpg.exists() and jpg.stat().st_size else png
        dims = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)], capture_output=True,
                              text=True, timeout=15).stdout.split()
        png.unlink(missing_ok=True) if path == jpg else None
        return Shot(display, path, int(dims[-3]), int(dims[-1]))


# ---------------------------------------------------------------------------- the controller
@dataclass
class ActionResult:
    ok: bool
    text: str
    snapshot: WindowSnapshot | None = None
    needs_approval: str = ""        # app name BLINK must ask about before continuing
    shot: Shot | None = None
    dialog: str = ""                # a system pop-up is in the way: what to tell Chad (the job pauses)

    def report(self) -> str:
        """What the model sees: the outcome, then the fresh element list."""
        out = self.text
        if self.snapshot is not None:
            out += "\n\n" + self.snapshot.text()
        if self.shot is not None:
            out += (f"\n\nScreenshot of display {self.shot.display.index}: {self.shot.path} "
                    f"({self.shot.width}x{self.shot.height}; click in these pixels with display={self.shot.display.index})")
        return out


WRITE, READ = True, False


class MacController:
    """
    Every action: stopped? screen locked? which app is in front, and may we touch it?
    Then act (pressing an accessibility element first, a mouse click only when that can't work),
    wait for the app to settle, and return the outcome with a fresh element list.
    """

    def __init__(self, system: Any, policy: Any, stop: Any, shots_dir: Any = None, max_px: int = 1600,
                 settle: float = 0.35, sleep: Any = time.sleep, action_log: Any = None, highlight: Any = None,
                 highlight_wait: float = 0.45) -> None:
        from pathlib import Path
        self.highlight, self.highlight_wait = highlight, highlight_wait
        self.sys, self.policy, self.stop = system, policy, stop
        self.shots_dir = Path(shots_dir) if shots_dir else Path(__file__).resolve().parents[1] / "data" / "control"
        self.max_px, self.settle, self.sleep = max_px, settle, sleep
        self.action_log = action_log or _log_action
        self.snapshot: WindowSnapshot | None = None
        self.shots: dict[int, Shot] = {}
        self._numbers: dict[tuple, int] = {}     # control -> its number, stable for the whole job
        self._next_number = 1

    def _read(self) -> WindowSnapshot:
        """Read the window and keep each control's number stable across re-reads, so a number the model
        saw a step ago can't silently point at a different button when rows appear or disappear."""
        snap = read_window(self.sys)
        seen, unique = set(), []
        for e in snap.elements:
            pos = (round(e.position[0] / 6), round(e.position[1] / 6)) if e.position else None
            key = (snap.app.pid if snap.app else 0, e.role, e.label, pos)
            if key in seen:
                continue                       # the same control listed twice (Chrome does this): keep one
            seen.add(key)
            unique.append(e)
            if key not in self._numbers:
                self._numbers[key] = self._next_number
                self._next_number += 1
            e.index = self._numbers[key]
        snap.elements = unique
        self.snapshot = snap
        return snap

    # ------------------------------------------------------------------ guards
    def _guard(self, write: bool, page: bool = True) -> ActionResult | None:
        """page=False: an action that's fine on a page whose address can't be read (scrolling)."""
        self.stop.check()
        if self.sys.screen_locked():
            return ActionResult(False, LOCKED)
        if write:
            blocked = self._dialog_block()
            if blocked:
                return blocked
        app = self.sys.focused_app()
        from blink.control.safety import bad_scheme, is_browser
        browser = app is not None and is_browser(app.name)
        url, popup = page_place(self.sys, app) if browser else ("", None)     # read fresh before every action: a click can navigate
        title = self._window_title(app)
        if popup is not None and popup.owner is not None:       # a pop-up has no title: use its window's
            title = str(self.sys.attrs(popup.owner, ["AXTitle"]).get("AXTitle") or title)
        verdict = self.policy.classify(app, title, url)
        if not verdict.can_read:
            return ActionResult(False, f"Refused: {verdict.reason}.")
        if write and verdict.kind == "needs_approval":
            return ActionResult(False, f"Paused: {verdict.reason}. Ask Chad first.", needs_approval=app.name)
        if write and popup is not None and page and (bad_scheme(url) or not url):
            why = (f"the page behind this pop-up is a {bad_scheme(url)}: address" if url
                   else "I can't tell which page this pop-up belongs to")
            return ActionResult(False, f"Refused: {why}, so I won't touch it. {ANSWER_POPUP}")
        if write and browser and bad_scheme(url):
            return ActionResult(False, f"Refused: this page is a {bad_scheme(url)}: address, and I only read those. "
                                "Open an ordinary web address and ask again.")
        if write and browser and page and not url:
            return ActionResult(False, "Refused: I can't read this page's address, so I'll only read and scroll here. "
                                "Reload the page or click its address bar, then ask again.")
        return None

    def _dialog_block(self, just: bool = False) -> ActionResult | None:
        """A system pop-up is showing: refuse this step and tell Chad whose pop-up it is (the job pauses)."""
        owner = self.sys.system_dialog()
        if not owner:
            return None
        title = ""
        try:
            title = self.sys.dialog_title(owner) if hasattr(self.sys, "dialog_title") else ""
        except Exception:
            title = ""
        tell = describe_dialog(owner, title)
        return ActionResult(False, f"Paused: a system dialog from {owner} {'just appeared' if just else 'is showing'}"
                                   f", so I won't act over it. {tell}.", dialog=tell)

    def _guard_point(self, x: float, y: float) -> ActionResult | None:
        """A mouse click lands on whatever is at that point: check that app too."""
        app = self.sys.app_at(x, y)
        verdict = self.policy.classify(app)
        if app is None:
            return ActionResult(False, f"Refused: I can't tell what is at ({x:.0f}, {y:.0f}). Read the window "
                                "again and use a numbered element.")
        if verdict.kind == "needs_approval":
            return ActionResult(False, f"Paused: {verdict.reason}. Ask Chad first.", needs_approval=app.name)
        if not verdict.can_write:
            return ActionResult(False, f"Refused: {verdict.reason}.")
        return None

    def _window_title(self, app: AppInfo | None) -> str:
        if app is None:
            return ""
        win = self.sys.window(app)
        return str(self.sys.attrs(win, ["AXTitle"]).get("AXTitle") or "") if win is not None else ""

    # ------------------------------------------------------------------ reading
    def read(self) -> ActionResult:
        refused = self._guard(READ)
        if refused:
            return self._done("read", {}, refused)
        self._read()
        return self._done("read", {}, ActionResult(not self.snapshot.error, "Current window:", self.snapshot))

    def screenshot(self, display: int | None = None) -> ActionResult:
        refused = self._guard(READ)
        if refused:
            return self._done("screenshot", {"display": display}, refused)
        displays = self.sys.displays()
        target = next((d for d in displays if d.index == display), None) if display else self._front_display(displays)
        if target is None:
            return self._done("screenshot", {"display": display},
                              ActionResult(False, f"There's no display {display}; there are {len(displays)}."))
        try:
            shot = self.sys.screenshot(target, self.shots_dir, self.max_px)
        except Exception as e:
            return self._done("screenshot", {"display": display}, ActionResult(False, f"Screenshot failed: {e}"))
        self.shots[target.index] = shot
        return self._done("screenshot", {"display": target.index}, ActionResult(True, "Screenshot taken.", shot=shot))

    def _front_display(self, displays: list[Display]) -> Display | None:
        snap = self.snapshot
        app = self.sys.focused_app()
        win = self.sys.window(app) if app else None
        a = self.sys.attrs(win, ["AXPosition", "AXSize"]) if win is not None else {}
        pos, size = _pair(a.get("AXPosition")), _pair(a.get("AXSize"))
        if pos and size:
            d = display_at(displays, pos[0] + size[0] / 2, pos[1] + size[1] / 2)
            if d:
                return d
        del snap
        return next((d for d in displays if d.main), displays[0] if displays else None)

    # ------------------------------------------------------------------ acting
    def click(self, element: int | None = None, x: float | None = None, y: float | None = None,
              display: int | None = None, double: bool = False, label: str | None = None) -> ActionResult:
        name = "double_click" if double else "click"
        args = {"element": element, "x": x, "y": y, "display": display}
        refused = self._guard(WRITE)
        if refused:
            return self._done(name, args, refused)
        if element is not None:
            el, err = self._element(element, label)
            if err:
                return self._done(name, args, err)
            if not el.enabled:
                return self._done(name, args, ActionResult(False, f"[{element}] is disabled."))
            self._show_target(el)
            if not double and "AXPress" in el.actions and self.sys.press(el.ref):
                return self._after(name, args, f"Pressed [{element}] {_quote(el.label or el.role)}.")
            if el.center is None:
                return self._done(name, args, ActionResult(False, f"[{element}] has no position to click."))
            px, py = el.center
            what = f"[{element}] {_quote(el.label or el.role)}"
        else:
            point, err = self._screen_point(x, y, display)
            if err:
                return self._done(name, args, err)
            px, py = point
            what = f"({x:.0f}, {y:.0f}) on display {display or self._only_shot_display()}"
        refused = self._guard_point(px, py)
        if refused:
            return self._done(name, args, refused)
        if element is None and self._show_target((px - 18, py - 18, 36, 36)):
            refused = self._guard_point(px, py)       # the overlay is gone again: check what's there once more
            if refused:
                return self._done(name, args, refused)
        self.stop.check()
        blocked = self._dialog_block(just=True)
        if blocked:
            return self._done(name, args, blocked)
        with self.stop.own_mouse_move(px, py):
            self.sys.click(px, py, 2 if double else 1)
        return self._after(name, args, f"{'Double-clicked' if double else 'Clicked'} {what}.")

    TYPE_CHUNK = 16     # characters typed between focus re-checks

    def _keyboard_target(self, require_field: bool = True) -> tuple[Any, Any, ActionResult | None]:
        """
        Who would receive keystrokes right now? The app must be confirmed frontmost (keyboard focus,
        not just the top window), with a readable, non-secure focused element and no system dialog.
        Anything unconfirmed is a refusal, never a guess.
        """
        blocked = self._dialog_block()
        if blocked:
            return None, None, blocked
        if self.sys.secure_input_on():
            return None, None, ActionResult(False, SECURE_INPUT)
        app = self.sys.focused_app()
        if app is None or self.sys.is_frontmost(app) is not True:
            return None, None, ActionResult(False, "Refused: I can't confirm which app has keyboard focus. Click the "
                                            "window you want and ask again.")
        el = self.sys.focused_element(app)
        if el is None:
            if not require_field:
                return app, None, None            # a shortcut can go to an app with no focused field
            return app, None, ActionResult(False, "Refused: I can't tell which field has focus, so I won't type. "
                                           "Click into the field and ask again.")
        a = self.sys.attrs(el, ["AXRole", "AXSubrole"])
        if str(a.get("AXSubrole") or "") in SECURE_SUBROLES:
            return app, el, ActionResult(False, PASSWORD_FIELD)
        if require_field and str(a.get("AXRole") or "") not in TYPABLE_ROLES:
            # Without a text field, letters act as shortcuts (in Gmail one key archives or deletes).
            return app, el, ActionResult(False, "Refused: no text field has focus, so typed letters could act as "
                                         "shortcuts. Click into the field first.")
        return app, el, None

    def _still_target(self, app: Any, el: Any, require_field: bool = True) -> ActionResult | None:
        """Right before each burst of keys: same app frontmost, same field focused, nothing popped up.
        Shortcuts (press_keys) pass require_field=False: they don't need a text field to have focus."""
        now_app, now_el, refused = self._keyboard_target(require_field=require_field)
        if refused:
            return refused
        if now_app.pid != app.pid:
            return ActionResult(False, f"Refused: keyboard focus moved to {now_app.name}, so I stopped typing. "
                                "Click back into the field and ask again.")
        if el is not None and not self.sys.same_element(now_el, el):
            return ActionResult(False, "Refused: the focused field changed, so I stopped. Click back into the field "
                                "and ask again.")
        return None

    def type_text(self, text: str, element: int | None = None, label: str | None = None) -> ActionResult:
        args = {"text_len": len(text), "element": element}
        refused = self._guard(WRITE)
        if refused:
            return self._done("type_text", args, refused)
        from blink.control.safety import bad_scheme, blocked_site
        word = text.strip()
        if bad_scheme(word):
            return self._done("type_text", args, ActionResult(False, f"Refused: I don't enter {bad_scheme(word)}: addresses."))
        if word and " " not in word and "." in word and blocked_site(word):
            return self._done("type_text", args, ActionResult(False, f"Refused: {blocked_site(word)}."))
        if element is not None:
            el, err = self._element(element, label)
            if err:
                return self._done("type_text", args, err)
            if el.secure:
                return self._done("type_text", args, ActionResult(False, PASSWORD_FIELD))
            if el.role not in TYPABLE_ROLES:
                return self._done("type_text", args, ActionResult(
                    False, f"Refused: [{element}] is a {el.role}, not a text field, so I won't type into it."))
            self._show_target(el)
            if not self.sys.focus(el.ref) and el.center:
                cx, cy = el.center
                refused = self._guard_point(cx, cy)
                if refused:
                    return self._done("type_text", args, refused)
                with self.stop.own_mouse_move(cx, cy):
                    self.sys.click(cx, cy)
            self.sleep(0.1)
        app, target, refused = self._keyboard_target()
        if refused:
            return self._done("type_text", args, refused)
        if element is not None and not self.sys.same_element(target, el.ref):
            return self._done("type_text", args, ActionResult(False, f"Refused: I couldn't confirm [{element}] has focus."))
        typed = 0
        for i in range(0, len(text), self.TYPE_CHUNK):
            self.stop.check()
            refused = self._still_target(app, target)
            if refused:
                refused.text += f" Typed {typed} of {len(text)} characters, then stopped."
                return self._done("type_text", args, refused)
            chunk = text[i:i + self.TYPE_CHUNK]
            self.sys.type_unicode(chunk, pid=app.pid)
            typed += len(chunk)
        return self._after("type_text", args, f"Typed {len(text)} characters.")

    def press_keys(self, keys: str) -> ActionResult:
        args = {"keys": keys}
        try:
            combos = parse_keys(keys)
        except ValueError as e:
            return self._done("press_keys", args, ActionResult(False, f"Couldn't press that: {e}."))
        refused = self._guard(WRITE)
        if refused:
            return self._done("press_keys", args, refused)
        app, target, refused = self._keyboard_target(require_field=False)
        if refused:
            return self._done("press_keys", args, refused)
        for combo in combos:
            self.stop.check()
            refused = (self._still_target(app, target, require_field=False) if target is not None
                       else self._front_only(app))
            if refused:
                return self._done("press_keys", args, refused)
            if combo.key == "escape" and not combo.modifiers:
                with self.stop.own_escape():
                    self.sys.key(combo, pid=app.pid)
            else:
                self.sys.key(combo, pid=app.pid)
        return self._after("press_keys", args, f"Pressed {', '.join(map(str, combos))}.")

    def scroll(self, direction: str, amount: int = 3, element: int | None = None, x: float | None = None,
               y: float | None = None, display: int | None = None) -> ActionResult:
        args = {"direction": direction, "amount": amount, "element": element, "x": x, "y": y, "display": display}
        refused = self._guard(WRITE, page=False)
        if refused:
            return self._done("scroll", args, refused)
        amount = max(1, min(int(amount), 15))
        dy, dx = {"up": (amount, 0), "down": (-amount, 0), "left": (0, amount), "right": (0, -amount)}.get(
            direction.lower(), (None, None))
        if dy is None:
            return self._done("scroll", args, ActionResult(False, "Scroll up, down, left or right."))
        if element is not None:
            el, err = self._element(element)
            if err:
                return self._done("scroll", args, err)
            point = el.center
        elif x is not None and y is not None:
            point, err = self._screen_point(x, y, display)
            if err:
                return self._done("scroll", args, err)
        else:
            point = self._front_window_center()
        if point is None:
            return self._done("scroll", args, ActionResult(False, "I don't know where to scroll."))
        refused = self._guard_point(*point)
        if refused:
            return self._done("scroll", args, refused)
        self.stop.check()
        with self.stop.own_mouse_move(*point):
            self.sys.move_mouse(*point)
            self.sys.scroll(dy, dx)
        return self._after("scroll", args, f"Scrolled {direction} {amount}.")

    def read_text(self) -> ActionResult:
        """The words visible in the window (the page, in a browser), in reading order."""
        refused = self._guard(READ)
        if refused:
            return self._done("read_text", {}, refused)
        text, note = read_text(self.sys)
        body = text or "(no readable text)"
        if note:
            body += f"\n({note})"
        return self._done("read_text", {}, ActionResult(True, "Text on screen:\n" + body))

    def open_url(self, url: str, browser: str | None = None) -> ActionResult:
        """Open an address in a new tab (Safari, Chrome...). Refuses blocked sites and javascript:/data:/file:."""
        from blink.control.safety import bad_scheme, blocked_site, is_browser, url_host
        args = {"url": url, "browser": browser}
        self.stop.check()
        if self.sys.screen_locked():
            return self._done("open_url", args, ActionResult(False, LOCKED))
        url = (url or "").strip()
        if bad_scheme(url):
            return self._done("open_url", args, ActionResult(False, f"Refused: I don't open {bad_scheme(url)}: addresses."))
        if "://" in url and not url.lower().startswith(("http://", "https://")):
            return self._done("open_url", args, ActionResult(False, "Refused: only http and https addresses."))
        if "://" not in url:
            url = "https://" + url
        why = blocked_site(url)
        if why:
            return self._done("open_url", args, ActionResult(False, f"Refused: {why}."))
        front = self.sys.focused_app()
        name = browser or (front.name if front and is_browser(front.name) else "Safari")
        if not is_browser(name):
            return self._done("open_url", args, ActionResult(False, f"{name} isn't a web browser."))
        verdict = self.policy.classify(AppInfo(-1, name))
        if verdict.kind == "blocked":
            return self._done("open_url", args, ActionResult(False, f"Refused: {verdict.reason}."))
        if verdict.kind == "needs_approval":
            return self._done("open_url", args, ActionResult(False, f"Paused: {verdict.reason}. Ask Chad first.",
                                                             needs_approval=name))
        if not self.sys.open_url(url, name):
            return self._done("open_url", args, ActionResult(False, f"{name} couldn't open that address."))
        host = url_host(url)
        for _ in range(50):                       # up to ~5 s for the new tab to show that site
            self.stop.check()
            app = self.sys.focused_app()
            if app and app.name.lower() == name.lower() and url_host(page_url(self.sys, app)).endswith(
                    host.removeprefix("www.")):
                break
            self.sleep(0.1)
        return self._after("open_url", args, f"Opened {url} in a new {name} tab.")

    def wait(self, seconds: float) -> ActionResult:
        seconds = max(0.1, min(float(seconds), 5.0))
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.stop.check()
            self.sleep(min(0.1, end - time.monotonic()))
        return self.read()

    def open_app(self, name: str) -> ActionResult:
        from blink.control.safety import canonical_app_name
        args = {"app": name}
        name = canonical_app_name(name)        # "Settings" / "System Preferences" -> "System Settings"
        self.stop.check()
        if self.sys.screen_locked():
            return self._done("open_app", args, ActionResult(False, LOCKED))
        verdict = self.policy.classify(AppInfo(-1, name))
        if verdict.kind == "blocked":
            return self._done("open_app", args, ActionResult(False, f"Refused: {verdict.reason}."))
        if verdict.kind == "needs_approval":
            return self._done("open_app", args, ActionResult(False, f"Paused: {verdict.reason}. Ask Chad first.",
                                                             needs_approval=name))
        if not self.sys.open_app(name):
            return self._done("open_app", args, ActionResult(False, f"I couldn't find an app called {name}. "
                                                             "Check the name and ask again."))
        for _ in range(50):                       # up to ~5 s for that very app to come to the front
            self.stop.check()
            app = self.sys.focused_app()
            if app and app.name.lower() == name.lower() and self.sys.window(app) is not None:
                break
            self.sleep(0.1)
        else:
            front = self.sys.focused_app()
            if front is None or front.name.lower() != name.lower():
                self._read()
                return self._done("open_app", args, ActionResult(
                    False, f"I asked macOS to open {name}, but {front.name if front else 'nothing'} is still in front. "
                    "Read the window before going on.", self.snapshot))
        return self._after("open_app", args, f"Opened {name}.")

    # ------------------------------------------------------------------ helpers
    def _show_target(self, target: Any) -> bool:
        """Flash a ring where BLINK is about to act, then give it time to fade before acting."""
        if self.highlight is None:
            return False
        if isinstance(target, Element):
            if not target.position or not target.size:
                return False
            target = (*target.position, *target.size)
        try:
            self.highlight(tuple(float(v) for v in target))
        except Exception:
            return False
        end = time.monotonic() + self.highlight_wait
        while time.monotonic() < end:
            self.stop.check()
            self.sleep(min(0.05, max(0.0, end - time.monotonic())))
        return True

    def _element(self, index: int, label: str | None = None) -> tuple[Element | None, ActionResult | None]:
        snap = self.snapshot
        el = next((e for e in snap.elements if e.index == index), None) if snap else None
        if el is None:
            return None, ActionResult(False, f"There's no element [{index}] in the current list. Read the window again.")
        if label is not None and label.strip() and label.strip() != el.label:
            return None, ActionResult(False, f"[{index}] is now {_quote(el.label or el.role)}, not {_quote(label)}. "
                                      "Nothing was pressed; use the latest list.", snap)
        if not self.sys.alive(el.ref):
            self._read()
            return None, ActionResult(False, f"[{index}] is gone; the window changed.", self.snapshot)
        return el, None

    def _screen_point(self, x, y, display) -> tuple[tuple[float, float] | None, ActionResult | None]:
        if x is None or y is None:
            return None, ActionResult(False, "Give an element number, or x and y from a screenshot.")
        idx = display or self._only_shot_display()
        shot = self.shots.get(idx) if idx else None
        if shot is None:
            return None, ActionResult(False, "Take a screenshot of that display first, then click in its pixels.")
        try:
            return image_to_screen(shot, float(x), float(y)), None
        except ValueError as e:
            return None, ActionResult(False, str(e))

    def _only_shot_display(self) -> int | None:
        return next(iter(self.shots)) if len(self.shots) == 1 else None

    def _front_window_center(self) -> tuple[float, float] | None:
        app = self.sys.focused_app()
        win = self.sys.window(app) if app else None
        a = self.sys.attrs(win, ["AXPosition", "AXSize"]) if win is not None else {}
        pos, size = _pair(a.get("AXPosition")), _pair(a.get("AXSize"))
        return (pos[0] + size[0] / 2, pos[1] + size[1] / 2) if pos and size else None

    def _front_only(self, app: Any) -> ActionResult | None:
        """Key presses with no focused field: still the same app frontmost, no dialog, no Secure Input."""
        blocked = self._dialog_block()
        if blocked:
            return blocked
        if self.sys.secure_input_on():
            return ActionResult(False, SECURE_INPUT)
        now = self.sys.focused_app()
        if now is None or now.pid != app.pid or self.sys.is_frontmost(app) is not True:
            return ActionResult(False, "Refused: keyboard focus moved away from the app I checked. Click back into "
                                "it and ask again.")
        return None

    def _after(self, name: str, args: dict, text: str) -> ActionResult:
        self.sleep(self.settle)
        self._read()
        return self._done(name, args, ActionResult(True, text, self.snapshot))

    def _done(self, name: str, args: dict, result: ActionResult) -> ActionResult:
        try:
            self.action_log(name, args, result)
        except Exception:
            pass
        return result


def _log_action(name: str, args: dict, result: ActionResult) -> None:
    """One line per action in blink/logs/actions.log. Typed text is never logged, only its length."""
    import json
    from blink.tools.registry import ACTIONS_LOG
    safe = {k: v for k, v in args.items() if k != "text" and v is not None}
    entry = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "tool": "screen_control", "action": name, "args": safe,
             "ok": result.ok, "result": result.text[:200], "needs_approval": result.needs_approval or None}
    ACTIONS_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(ACTIONS_LOG, "a") as f:
        f.write(json.dumps(entry, default=str) + "\n")


# ---------------------------------------------------------------------------- demo
def demo(system: Any = None, out=print, pause: float = 1.0, sleep: Any = time.sleep) -> int:
    """
    Add 2 + 2 in Calculator by pressing its buttons (All Clear first, since Calculator keeps the last
    calculation), pausing `pause` seconds between presses so a mouse-move stop can be tried, then read
    the display back and check it says 4. Calculator only.
    """
    from blink.control.safety import Policy
    from blink.control.stop import StopMonitor, Stopped
    system = system or MacSystem()
    stop = StopMonitor(system.mouse_position)
    ctrl = MacController(system, Policy(["Calculator"]), stop, sleep=sleep)
    stop.start()
    try:
        r = ctrl.open_app("Calculator")
        out(r.text)
        if not r.ok:
            return 1
        snap = r.snapshot or ctrl.read().snapshot
        steps = (("All Clear", "Clear"), ("2",), ("Add",), ("2",), ("Equals",))
        for step_no, label in enumerate(steps, 1):
            el = next((e for e in (snap.elements if snap else []) if e.role == "AXButton" and e.label in label), None)
            if el is None:
                where = f"{snap.app.name if snap and snap.app else 'no app'}: " + ", ".join(
                    e.label for e in (snap.elements if snap else [])[:12])
                out(f"Couldn't find Calculator's {label[0]} button (I see {where}).")
                return 1
            r = ctrl.click(element=el.index)
            out(r.text)
            if not r.ok:
                return 1
            snap = r.snapshot
            if step_no == len(steps):
                break                              # no pause after the last press: read the answer
            end = time.monotonic() + pause
            while time.monotonic() < end:          # stop-aware pause between presses
                stop.check()
                sleep(0.05)
        texts = [e.label for e in snap.elements if e.role == "AXStaticText" and e.label]
        answer = texts[-1] if texts else "?"
        out(f"Calculator shows: {answer}")
        return 0 if answer.replace(",", "").strip() == "4" else 1
    except Stopped as e:
        out(f"Stopped: {e}.")
        return 4
    finally:
        stop.close()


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
    ap.add_argument("--demo", action="store_true", help="add 2 + 2 in Calculator (presses its buttons)")
    ap.add_argument("--job", metavar="GOAL", help="run one real screen-control job through Claude Code "
                    "(test only: forces SCREEN_CONTROL on for this run; anything needing a yes is cancelled)")
    ap.add_argument("--test-limit", type=int, metavar="N", help="with --job: BLINK's daily Claude Code soft "
                    "limit for this one run (.env is not changed)")
    args = ap.parse_args(argv)
    if not (args.check or args.inspect or args.demo or args.job):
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
        if args.inspect or args.demo or args.job:
            return 2
    if args.job:
        return _run_job(args.job, args.test_limit)
    if args.demo:
        print("\nDemo: 2 + 2 in Calculator. Move the mouse to stop it.\n")
        return demo()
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
        if snap.app is not None:
            t0 = time.monotonic()
            text, note = read_text(backend, snap.app)
            print(f"\nPage address: {page_url(backend, snap.app) or '(none)'}")
            print(f"Text reader ({time.monotonic() - t0:.2f} s, {len(text)} chars{'; ' + note if note else ''}):\n"
                  f"{text[:400]}")
        return 0 if not snap.error else 1
    return 0


def _run_job(goal: str, test_limit: int | None = None) -> int:
    import asyncio
    import dataclasses
    from blink.config import settings
    from blink.control import session
    from blink.cost.tracker import CostTracker
    cfg = dataclasses.replace(settings, screen_control=True)
    tracker = None
    if test_limit:
        cfg = dataclasses.replace(cfg, claude_code_daily_soft_limit=test_limit)
        tracker = CostTracker(cfg=cfg)
    print(f"\nJob: {goal}\n(move the mouse to stop it)\n", flush=True)

    async def go():
        started = time.monotonic()
        r = await session.operate(goal, cfg, tracker=tracker)
        if r.kind == "confirm":
            print(f"Needs a yes: {r.question}\n(no one to answer here: cancelling)")
            await session.cancel_current("cancelled by the test runner")
        print(f"Result ({r.kind}, {time.monotonic() - started:.1f} s): {r.text or r.question}")
        return 0 if r.kind in ("done", "confirm") else 1
    return asyncio.run(go())


if __name__ == "__main__":
    sys.exit(main())
