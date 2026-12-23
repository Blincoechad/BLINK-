"""Screen control, Phase 2 (hands): coordinates, keys, safety, stopping, the controller and --demo.
Everything runs on a fake Mac: no real mouse, keyboard or app is touched."""
import json
import threading
import time

import pytest

from blink.control import mac
from blink.control.mac import (AppInfo, Display, MacController, Shot, display_at, image_to_screen, parse_keys,
                               screen_to_image)
from blink.control.safety import Policy, needs_yes
from blink.control.stop import StopMonitor, Stopped
from tests.test_control_mac import FakeBackend, Node, btn

# Chad's real layout: main 2560x1440, a Retina display to the left at a negative origin, a portrait one right.
MAIN = Display(1, 0, 0, 2560, 1440, 2560, 1440, main=True)
RETINA = Display(2, -2048, -110, 2048, 1280, 4096, 2560)
PORTRAIT = Display(3, 2560, -411, 1080, 1920, 1080, 1920)


# ---------------------------------------------------------------------------- coordinates
def test_main_display_scaled_screenshot():
    shot = Shot(MAIN, None, 1600, 900)               # 2560x1440 shrunk to 1600 wide
    assert image_to_screen(shot, 800, 450) == (1280, 720)
    assert image_to_screen(shot, 0, 0) == (0, 0)


def test_retina_display_with_negative_origin():
    shot = Shot(RETINA, None, 1600, 1000)            # 4096x2560 pixels = 2048x1280 points, shrunk
    assert image_to_screen(shot, 800, 500) == (-1024, 530)
    assert image_to_screen(shot, 0, 0) == (-2048, -110)


def test_portrait_display_above_the_main_top_edge():
    shot = Shot(PORTRAIT, None, 900, 1600)
    x, y = image_to_screen(shot, 450, 800)
    assert (x, y) == (3100, 549)
    assert display_at([MAIN, RETINA, PORTRAIT], x, y) is PORTRAIT


def test_far_edge_stays_on_that_display_and_out_of_range_is_refused():
    shot = Shot(MAIN, None, 1600, 900)
    x, y = image_to_screen(shot, 1600, 900)
    assert display_at([MAIN, RETINA, PORTRAIT], x, y) is MAIN
    with pytest.raises(ValueError):
        image_to_screen(shot, 1700, 10)


def test_round_trip():
    shot = Shot(RETINA, None, 1600, 1000)
    assert screen_to_image(shot, *image_to_screen(shot, 123, 456)) == pytest.approx((123, 456))


def test_parse_keys():
    assert [str(c) for c in parse_keys("cmd+shift+n")] == ["shift+cmd+n"]
    assert [str(c) for c in parse_keys("cmd+a, delete")] == ["cmd+a", "delete"]
    assert [str(c) for c in parse_keys("down down enter Esc")] == ["down", "down", "return", "escape"]
    for bad in ("cmd+", "hyper+a", "cmd+notakey", ""):
        with pytest.raises(ValueError):
            parse_keys(bad)


# ---------------------------------------------------------------------------- safety
def app(name, bundle="", pid=100):
    return AppInfo(pid, name, bundle)


@pytest.mark.parametrize("a", [app("1Password 8", "com.1password.1password"), app("Keychain Access"),
                               app("Passwords", "com.apple.Passwords"), app("Bitwarden"),
                               app("Robinhood"), app("Chase Mobile"), app("Electron", "com.github.Electron"),
                               app("Python", pid=__import__("os").getpid())])
def test_blocked_apps(a):
    assert Policy(["Calculator", a.name]).classify(a).kind == "blocked"     # even if listed


def test_banking_page_in_an_allowed_browser_is_blocked():
    p = Policy(["Safari"])
    # No readable address: a blocked domain in the title still blocks (writes need an address anyway).
    assert p.classify(app("Safari"), "Sign in - chase.com").kind == "blocked"
    assert p.classify(app("Safari"), "Weather - Lakeland").kind == "allowed"


def test_editors_needs_approval_and_job_approval():
    p = Policy(["Calculator", "TextEdit", "Calendar", "Notes", "Code", "Terminal"])
    assert p.classify(app("Code", "com.microsoft.VSCode")).kind == "editor"
    assert p.classify(app("Terminal", "com.apple.Terminal")).kind == "editor"
    assert p.classify(app("Calculator")).kind == "allowed"
    assert p.classify(app("Barcode Scanner")).kind == "needs_approval"    # whole words: "code" isn't in it
    assert p.classify(app("Safari")).kind == "needs_approval"
    p.approve_for_job("Safari")
    assert p.classify(app("Safari")).kind == "allowed"
    p.end_job()
    assert p.classify(app("Safari")).kind == "needs_approval"


# ---------------------------------------------------------------------------- spoken yes
@pytest.mark.parametrize("args,ask", [
    (dict(app_name="Calculator", label="Delete"), False),          # Calculator's backspace
    (dict(app_name="Calculator", label="All Clear"), False),
    (dict(app_name="Calendar", label="Week"), False),
    (dict(app_name="Mail", label="Delete"), True),
    (dict(app_name="Messages", label="Send"), True),
    (dict(app_name="Safari", label="Place Order"), True),
    (dict(app_name="Notes", label="Move to Trash"), True),
    (dict(app_name="Settings app", label="Sign Out"), True),
    (dict(app_name="Messages", keys="return", focused_role="AXTextArea"), True),
    (dict(app_name="TextEdit", keys="return", focused_role="AXTextArea"), False),
    (dict(app_name="Safari", keys="return", focused_role="AXTextField"), True),     # might submit a form
    (dict(app_name="Calculator", keys="return"), False),
    (dict(app_name="Notes", keys="cmd+return"), True),
    (dict(app_name="Finder", keys="cmd+delete"), True),
    (dict(app_name="SomeApp", label="", role="AXButton", known_label=False), True),   # unsure -> ask
    (dict(app_name="TextEdit", label="Bold"), False),
])
def test_needs_yes(args, ask):
    assert bool(needs_yes(**args)) is ask


# ---------------------------------------------------------------------------- fake Mac
class FakeSystem(FakeBackend):
    def __init__(self, window, app=AppInfo(42, "Calculator", "com.apple.calculator"), **kw):
        super().__init__(window, app, **kw)
        self.events = []
        self.locked = False
        self.secure_input = False
        self.focused = None
        self.mouse = (500.0, 500.0)
        self.point_app = app
        self.shot_size = (1600, 900)
        self.on_press = None
        self.dialog = ""
        self.front = True               # the checked app has keyboard focus
        self.before_type = None          # hook: runs just before each burst of typing

    def is_frontmost(self, a):
        return self.front and self.app is not None and a.pid == self.app.pid

    def system_dialog(self):
        return self.dialog

    def same_element(self, a, b):
        return a is not None and a is b

    def displays(self):
        return [MAIN, RETINA, PORTRAIT]

    def screen_locked(self):
        return self.locked

    def secure_input_on(self):
        return self.secure_input

    def mouse_position(self):
        return self.mouse

    def app_at(self, x, y):
        return self.point_app

    def focused_element(self, a):
        return self.focused

    def press(self, el):
        if "AXPress" not in el.acts:
            return False
        self.events.append(("press", el.attrs.get("AXTitle")))
        if self.on_press:
            self.on_press(el)
        return True

    def focus(self, el):
        self.events.append(("focus", el.attrs.get("AXTitle")))
        self.focused = el
        return True

    def alive(self, el):
        return True

    def move_mouse(self, x, y):
        self.events.append(("move", x, y))
        self.mouse = (x, y)

    def click(self, x, y, count=1):
        self.events.append(("click", x, y, count))
        self.mouse = (x, y)

    def scroll(self, dy, dx=0):
        self.events.append(("scroll", dy, dx))

    def key(self, combo, pid=None):
        self.events.append(("key", str(combo), pid))

    def open_url(self, url, browser):
        self.events.append(("open_url", url, browser))
        return True

    def type_unicode(self, text, pid=None):
        self.events.append(("type", text, pid))
        if self.before_type:
            self.before_type(self)

    def open_app(self, name):
        self.events.append(("open", name))
        self.app = AppInfo(self.app.pid + 100 if self.app else 50, name)   # macOS brings it to the front
        return True

    def screenshot(self, display, out_dir, max_px=1600):
        w, h = self.shot_size
        return Shot(display, f"/tmp/control-{display.index}.jpg", w, h)


class Monitor(StopMonitor):
    def __init__(self, system, **kw):
        super().__init__(system.mouse_position, settle=0, **kw)


def controller(system, allowed=("Calculator", "TextEdit", "Calendar", "Notes"), log=None):
    stop = Monitor(system)
    stop._expected = system.mouse
    logged = log if log is not None else []
    c = MacController(system, Policy(list(allowed)), stop, settle=0, sleep=lambda s: None,
                      action_log=lambda n, a, r: logged.append((n, a, r)))
    c.logged = logged
    return c


def form_window():
    return Node("AXWindow", AXTitle="Sign in", children=[
        Node("AXTextField", actions=(), AXTitle="Email", AXPosition=(100, 100), AXSize=(200, 22)),
        Node("AXTextField", actions=(), AXSubrole="AXSecureTextField", AXTitle="Password", AXValue="secret",
             AXPosition=(100, 140), AXSize=(200, 22)),
        Node("AXButton", actions=(), AXTitle="Pixel thing", AXPosition=(100, 200), AXSize=(40, 20)),
    ])


# ---------------------------------------------------------------------------- the three you asked to see
def test_refuses_to_type_into_a_password_field():
    s = FakeSystem(form_window(), AppInfo(7, "TextEdit"))
    c = controller(s)
    c.read()
    pw = next(e for e in c.snapshot.elements if e.secure)
    r = c.type_text("hunter2", element=pw.index)
    assert not r.ok and "password field" in r.text
    # focus already on a password field (no element given)
    s.focused = form_window().kids[1]
    r2 = c.type_text("hunter2")
    assert not r2.ok and "password field" in r2.text
    # macOS Secure Input on anywhere
    s.focused, s.secure_input = form_window().kids[0], True
    r3 = c.type_text("hunter2")
    assert not r3.ok and "Secure Input" in r3.text
    assert not [e for e in s.events if e[0] == "type"], "nothing may be typed"
    assert all("hunter2" not in json.dumps(a) for _, a, _ in c.logged), "typed text never logged"


def test_refuses_a_blocked_app():
    for blocked in (AppInfo(9, "1Password 8", "com.1password.1password"),
                    AppInfo(9, "Passwords", "com.apple.Passwords"),
                    AppInfo(9, "Keychain Access", "com.apple.keychainaccess")):
        s = FakeSystem(form_window(), blocked)
        c = controller(s, allowed=("Calculator", blocked.name))
        for r in (c.read(), c.click(element=1), c.type_text("x"), c.press_keys("return"), c.screenshot()):
            assert not r.ok and "Refused" in r.text and "off limits" in r.text
        assert not s.events
        assert not c.open_app(blocked.name).ok


def test_stops_when_chad_moves_the_mouse():
    s = FakeSystem(form_window(), AppInfo(7, "TextEdit"))
    c = controller(s)
    stopped = []
    c.stop.on_stop(stopped.append)
    c.read()
    btn_el = next(e for e in c.snapshot.elements if e.label == "Pixel thing")
    assert c.click(element=btn_el.index).ok              # BLINK's own mouse click (no AXPress)
    c.stop.check_mouse()
    assert not c.stop.stopped, "BLINK's own mouse move must not count"
    s.mouse = (s.mouse[0] + 40, s.mouse[1])               # Chad grabs the mouse
    c.stop.check_mouse()
    assert c.stop.stopped and stopped == ["you moved the mouse"]
    with pytest.raises(Stopped):
        c.click(element=btn_el.index)
    assert [e for e in s.events if e[0] == "click"].__len__() == 1


def test_mouse_stop_within_half_a_second_with_the_real_thread():
    pos = [(10.0, 10.0)]
    m = StopMonitor(lambda: pos[0], poll=0.05)
    hit = threading.Event()
    m.on_stop(lambda r: hit.set())
    m.start()
    try:
        time.sleep(0.15)
        assert not m.stopped
        pos[0] = (300.0, 10.0)
        moved = time.monotonic()
        assert hit.wait(0.5) and time.monotonic() - moved < 0.5
    finally:
        m.close()


# ---------------------------------------------------------------------------- controller
def test_press_prefers_accessibility_over_the_mouse():
    s = FakeSystem(Node("AXWindow", children=[btn("Add", 10, 10)]))
    c = controller(s)
    c.read()
    r = c.click(element=1)
    assert r.ok and r.text == 'Pressed [1] "Add".' and s.events == [("press", "Add")]
    assert "App: Calculator" in r.report()


def test_editor_and_needs_approval_and_locked():
    s = FakeSystem(form_window(), AppInfo(5, "Code", "com.microsoft.VSCode"))
    c = controller(s, allowed=("Calculator", "TextEdit", "Code"))
    assert c.read().ok
    assert c.scroll("down", 2, element=1).ok           # editors: reading, scrolling, ordinary clicks are fine
    s.events.clear()
    s.app = AppInfo(6, "Safari", "com.apple.Safari")
    r = c.click(element=1)
    assert not r.ok and r.needs_approval == "Safari"
    s.app, s.locked = AppInfo(7, "TextEdit"), True
    assert "locked" in c.read().text and not s.events


def test_coordinate_click_maps_through_the_screenshot_and_checks_the_app_there():
    s = FakeSystem(form_window(), AppInfo(7, "TextEdit"))
    s.shot_size = (1600, 1000)
    c = controller(s)
    assert "screenshot" in c.click(x=10, y=10).text.lower()
    assert c.screenshot(display=2).ok
    r = c.click(x=800, y=500, display=2)
    assert r.ok and ("click", -1024.0, 530.0, 1) in s.events
    s.point_app = AppInfo(9, "Keychain Access", "com.apple.keychainaccess")   # something blocked behind
    r = c.click(x=100, y=100, display=2)
    assert not r.ok and "off limits" in r.text


def test_typing_logs_length_only_and_types_into_focused_field():
    s = FakeSystem(form_window(), AppInfo(7, "TextEdit"))
    c = controller(s)
    c.read()
    email = next(e for e in c.snapshot.elements if e.label == "Email")
    r = c.type_text("chad@example.com", element=email.index)
    assert r.ok and ("type", "chad@example.com", 7) in s.events and "16 characters" in r.text   # sent to TextEdit's pid
    name, args, _ = c.logged[-1]
    assert name == "type_text" and args["text_len"] == 16 and "text" not in args


def test_refuses_typing_when_focus_is_unknown():
    s = FakeSystem(form_window(), AppInfo(7, "TextEdit"))
    c = controller(s)
    r = c.type_text("hello")
    assert not r.ok and "can't tell which field" in r.text


def test_blinks_own_escape_does_not_stop_but_chads_does():
    watch = []
    s = FakeSystem(form_window(), AppInfo(7, "TextEdit"))
    c = controller(s)
    c.stop._set_escape_watch = watch.append
    c.stop._running.set()
    pressed_during = []
    orig_key = s.key

    def key(combo, pid=None):
        c.stop.escape_pressed()          # the orb reports BLINK's own Esc
        pressed_during.append(list(watch))
        orig_key(combo, pid)
    s.key = key
    assert c.press_keys("escape").ok and not c.stop.stopped
    assert pressed_during[0][-1] is False and watch[-1] is True     # shortcut paused around it, then back
    c.stop._own_escape_until = 0
    c.stop.escape_pressed()                                         # Chad presses Esc
    assert c.stop.stopped and c.stop.reason == "you pressed Escape"


def test_scroll_and_wait_and_open_app():
    s = FakeSystem(form_window(), AppInfo(7, "TextEdit"))
    c = controller(s)
    c.read()
    assert c.scroll("down", 5, element=1).ok and ("scroll", -5, 0) in s.events
    assert not c.scroll("sideways").ok
    assert c.wait(0.2).ok
    assert c.open_app("Notes").ok and ("open", "Notes") in s.events
    assert c.open_app("Safari").needs_approval == "Safari"


# ---------------------------------------------------------------------------- --demo
class FakeCalculator:
    """Calculator that keeps its last calculation until All Clear, like the real one."""

    def __init__(self):
        self.display = Node("AXStaticText", actions=(), AXValue="10,949", AXPosition=(2186, 317), AXSize=(97, 36))
        self.entry, self.acc, self.op = "10949", 0, None
        labels = ["All Clear", "7", "8", "9", "4", "5", "6", "1", "2", "3", "Add", "0", "Equals"]
        self.buttons = [btn(lab, 2073 + (i % 4) * 54, 361 + (i // 4) * 54) for i, lab in enumerate(labels)]
        self.window = Node("AXWindow", AXTitle="Calculator", children=[self.display, *self.buttons])
        self.cleared = False

    def press(self, el):
        lab = el.attrs["AXTitle"]
        if lab == "All Clear":
            self.entry, self.acc, self.op, self.cleared = "0", 0, None, True
        elif lab.isdigit():
            self.entry = lab if self.entry in ("0", "") or self.op == "new" else self.entry + lab
            if self.op == "new":
                self.op = "add"
        elif lab == "Add":
            self.acc, self.op = int(self.entry), "new"
        elif lab == "Equals":
            self.entry, self.op = str(self.acc + int(self.entry)), None
        self.display.attrs["AXValue"] = self.entry


def test_demo_clears_first_adds_and_confirms_four():
    calc = FakeCalculator()
    s = FakeSystem(calc.window)
    s.on_press = calc.press
    lines = []
    assert mac.demo(s, out=lines.append, pause=0, sleep=lambda t: None) == 0
    assert [e[1] for e in s.events if e[0] == "press"] == ["All Clear", "2", "Add", "2", "Equals"]
    assert calc.cleared and lines[-1] == "Calculator shows: 4"


def test_demo_stops_when_the_mouse_moves_mid_way():
    calc = FakeCalculator()
    s = FakeSystem(calc.window)
    presses = []

    def press(el):
        calc.press(el)
        presses.append(el)
        if len(presses) == 2:
            s.mouse = (s.mouse[0] + 100, s.mouse[1])        # Chad moves the mouse after "2"
    s.on_press = press
    lines = []
    code = mac.demo(s, out=lines.append, pause=0.3, sleep=time.sleep)
    assert code == 4 and lines[-1] == "Stopped: you moved the mouse."
    assert len(presses) == 2


def test_demo_reads_the_answer_right_after_equals():
    calc = FakeCalculator()
    s = FakeSystem(calc.window)
    presses = []

    def press(el):
        calc.press(el)
        presses.append(el.attrs["AXTitle"])
        if presses[-1] == "Equals":
            s.mouse = (s.mouse[0] + 100, s.mouse[1])     # a move after the last press can't spoil the answer
    s.on_press = press
    lines = []
    assert mac.demo(s, out=lines.append, pause=0.3, sleep=time.sleep) == 0
    assert lines[-1] == "Calculator shows: 4"



# ---------------------------------------------------------------------------- keyboard focus (gap closed before Phase 3)
def calc_with_field():
    field = Node("AXTextField", actions=(), AXTitle="Note", AXPosition=(100, 100), AXSize=(200, 22))
    other = Node("AXTextField", actions=(), AXTitle="Other", AXPosition=(100, 140), AXSize=(200, 22))
    return Node("AXWindow", AXTitle="Calculator", children=[field, other, btn("2", 10, 300)]), field, other


def test_system_dialog_over_calculator_blocks_typing_keys_and_clicks():
    win, field, _ = calc_with_field()
    s = FakeSystem(win)
    c = controller(s)
    c.read()
    s.focused = field
    s.dialog = "SecurityAgent"                 # a password prompt pops up over Calculator
    for r in (c.type_text("2+2"), c.press_keys("return"), c.click(element=3)):
        assert not r.ok and "system dialog from SecurityAgent" in r.text
    assert not [e for e in s.events if e[0] in ("type", "key", "click", "press")]


def test_dialog_appearing_between_the_check_and_the_typing():
    win, field, _ = calc_with_field()
    s = FakeSystem(win)
    c = controller(s)
    c.read()
    orig_focus = s.focus

    def focus_then_dialog(el):                 # the dialog appears after the checks began, before any key
        ok = orig_focus(el)
        s.dialog = "UserNotificationCenter"
        return ok
    s.focus = focus_then_dialog
    r = c.type_text("hello", element=1)
    assert not r.ok and "system dialog" in r.text
    assert not [e for e in s.events if e[0] == "type"]


def test_focus_moving_to_another_field_between_check_and_typing():
    win, field, other = calc_with_field()
    s = FakeSystem(win)
    c = controller(s)
    c.read()
    orig_focus = s.focus

    def focus_lands_elsewhere(el):             # we focus "Note", but focus ends up in "Other"
        orig_focus(el)
        s.focused = other
        return True
    s.focus = focus_lands_elsewhere
    r = c.type_text("hello", element=1)
    assert not r.ok and "couldn't confirm [1] has focus" in r.text
    assert not [e for e in s.events if e[0] == "type"]


def test_focus_moving_mid_typing_stops_the_rest():
    win, field, other = calc_with_field()
    s = FakeSystem(win)
    c = controller(s)
    c.read()
    s.focused = field
    s.before_type = lambda sys_: setattr(sys_, "focused", other)     # focus jumps after the first burst
    r = c.type_text("a" * 40)
    typed = "".join(e[1] for e in s.events if e[0] == "type")
    assert not r.ok and "focused field changed" in r.text and "Typed 16 of 40" in r.text
    assert typed == "a" * 16


def test_another_app_taking_keyboard_focus_is_refused():
    win, field, _ = calc_with_field()
    s = FakeSystem(win)
    c = controller(s)
    c.read()
    s.focused = field
    s.front = False                            # top window is Calculator, but keys would go elsewhere
    for r in (c.type_text("hi"), c.press_keys("cmd+a")):
        assert not r.ok and "can't confirm which app has keyboard focus" in r.text
    s.front = True
    s.before_type = lambda sys_: setattr(sys_, "app", AppInfo(99, "Messages", "com.apple.MobileSMS"))
    r = c.type_text("x" * 20)
    assert not r.ok and [e for e in s.events if e[0] == "type"][0][1] == "x" * 16


def test_keys_go_to_the_checked_apps_pid():
    win, field, _ = calc_with_field()
    s = FakeSystem(win)
    c = controller(s)
    c.read()
    s.focused = field
    assert c.press_keys("cmd+a, delete").ok
    assert [e for e in s.events if e[0] == "key"] == [("key", "cmd+a", 42), ("key", "delete", 42)]
    assert c.type_text("4").ok and ("type", "4", 42) in s.events


def test_open_app_windows_are_not_system_dialogs():
    # An open System Settings / Keychain window elsewhere must not block work in TextEdit
    # (those apps are blocked by the policy when in front, not treated as dialogs).
    for owner in ("system settings", "keychain access", "passwords"):
        assert owner not in mac.SYSTEM_DIALOG_OWNERS
    for owner in ("securityagent", "usernotificationcenter", "coreservicesuiagent", "loginwindow"):
        assert owner in mac.SYSTEM_DIALOG_OWNERS


def test_element_numbers_stay_stable_when_a_row_disappears():
    # Calculator's expression line vanishes after All Clear; buttons below must keep their numbers.
    expr = Node("AXStaticText", actions=(), AXValue="3+4", AXPosition=(2008, 290), AXSize=(275, 20))
    buttons = [btn("All Clear", 2127, 361), btn("6", 2181, 469), btn("Subtract", 2235, 469), btn("Equals", 2235, 577)]
    win = Node("AXWindow", children=[expr, *buttons])
    s = FakeSystem(win)
    c = controller(s)
    before = {e.label: e.index for e in c.read().snapshot.elements}
    win.kids.remove(expr)                                   # the row disappears
    after = {e.label: e.index for e in c.read().snapshot.elements}
    assert all(after[k] == before[k] for k in after)
    assert c.click(element=before["6"]).text == 'Pressed [%d] "6".' % before["6"]
    assert ("press", "6") in s.events and ("press", "Subtract") not in s.events


def test_label_mismatch_is_refused():
    s = FakeSystem(Node("AXWindow", children=[btn("6", 10, 10), btn("Subtract", 60, 10)]))
    c = controller(s)
    c.read()
    r = c.click(element=2, label="6")
    assert not r.ok and '[2] is now "Subtract", not "6"' in r.text and not s.events
    assert c.click(element=2, label="Subtract").ok


# ---------------------------------------------------------------------------- Part A: all apps
@pytest.mark.parametrize("app,kind", [
    (AppInfo(1, "Preview", "com.apple.Preview"), "allowed"),
    (AppInfo(2, "Weather", "com.apple.weather"), "allowed"),
    (AppInfo(3, "Terminal", "com.apple.Terminal"), "editor"),             # editors: ask before typing
    (AppInfo(4, "Visual Studio Code", "com.microsoft.VSCode"), "editor"),
    (AppInfo(5, "1Password", "com.1password.1password"), "blocked"),       # blocked still wins over *
    (AppInfo(6, "Passwords", "com.apple.Passwords"), "blocked"),
    (AppInfo(7, "Keychain Access", "com.apple.keychainaccess"), "blocked"),
    (AppInfo(8, "Robinhood", "com.robinhood"), "blocked"),
])
def test_star_means_any_app_but_blocked_and_view_only_come_first(app, kind):
    assert Policy(["*"]).classify(app).kind == kind


def test_star_still_blocks_own_process_and_bank_pages():
    p = Policy(["*"], own_pids={99})
    assert p.classify(AppInfo(99, "Python")).kind == "blocked"
    assert p.classify(AppInfo(1, "Preview"), "Statement from chase.com").kind == "blocked"


def test_without_star_unknown_apps_still_need_approval():
    assert Policy(["Calculator"]).classify(AppInfo(1, "Preview")).kind == "needs_approval"


@pytest.mark.parametrize("app,kw,asks", [
    # Finder
    ("Finder", dict(label="Move to Trash", role="AXMenuItem"), True),
    ("Finder", dict(label="Rename", role="AXMenuItem"), True),
    ("Finder", dict(label="Replace", role="AXButton"), True),
    ("Finder", dict(label="Install Zoom.pkg", role="AXCell"), True),
    ("Finder", dict(label="Open", role="AXMenuItem"), True),
    ("Finder", dict(label="Get Info", role="AXMenuItem"), False),
    ("Finder", dict(label="Downloads", role="AXRow"), False),        # the folder, not a Download button
    ("Safari", dict(label="Download", role="AXButton"), True),
    ("Finder", dict(keys="return", focused_role="AXOutline"), True),   # Return renames
    ("Finder", dict(keys="cmd+o"), True),
    ("Finder", dict(keys="cmd+delete"), True),
    ("Finder", dict(keys="cmd+f"), False),
    # apps never seen before
    ("Weather", dict(label="", role="AXButton", known_label=False), True),
    ("Weather", dict(label="OK", role="AXButton"), True),
    ("App Store", dict(label="Get", role="AXButton"), True),
    ("Preview", dict(label="Save", role="AXButton"), True),
    ("Preview", dict(label="Zoom In", role="AXButton"), False),
    ("Maps", dict(label="Directions", role="AXButton"), False),
    ("Reminders", dict(label="Delete", role="AXMenuItem"), True),      # context menu item
    ("Music", dict(label="Like", role="AXMenuItem"), True),
    ("Weather", dict(label="Settings", role="AXMenuBarItem"), False),  # opening a menu is harmless
])
def test_needs_yes_in_unfamiliar_apps(app, kw, asks):
    assert bool(needs_yes(app, **kw)) is asks, needs_yes(app, **kw)


def gmail_window():
    return Node("AXWindow", AXTitle="Inbox - Gmail", children=[
        Node("AXWebArea", actions=(), AXURL="https://mail.google.com/mail/u/0/#inbox", AXPosition=(0, 80),
             AXSize=(1200, 800), children=[
            Node("AXTextField", actions=(), AXTitle="Search mail", AXPosition=(200, 100), AXSize=(500, 30)),
            btn("Archive", 200, 160)])])


def test_type_text_refuses_without_a_real_text_field_focused():
    # Gmail on the web: focus is on the page, so "e" would archive and "#" would delete.
    s = FakeSystem(gmail_window(), AppInfo(5, "Safari", "com.apple.Safari"))
    s.focused = s.win.kids[0]                   # the web area itself
    c = controller(s, allowed=("*",))
    c.read()
    r = c.type_text("e#")
    assert not r.ok and "no text field has focus" in r.text
    assert not [e for e in s.events if e[0] in ("type", "key")]


def test_type_text_refuses_a_button_given_as_the_target():
    s = FakeSystem(gmail_window(), AppInfo(5, "Safari", "com.apple.Safari"))
    c = controller(s, allowed=("*",))
    c.read()
    archive = next(e for e in c.snapshot.elements if e.label == "Archive")
    r = c.type_text("hello", element=archive.index)
    assert not r.ok and "not a text field" in r.text and not s.events


def test_type_text_works_in_a_real_field_in_any_app():
    s = FakeSystem(gmail_window(), AppInfo(5, "Safari", "com.apple.Safari"))
    c = controller(s, allowed=("*",))
    c.read()
    field_ = next(e for e in c.snapshot.elements if e.label == "Search mail")
    assert c.type_text("lakeland", element=field_.index).ok
    assert ("type", "lakeland", 5) in s.events


def test_open_context_menu_is_listed():
    menu = Node("AXMenu", actions=(), children=[Node("AXMenuItem", AXTitle="Move to Trash", AXPosition=(300, 300),
                                                     AXSize=(150, 20))])
    s = FakeSystem(Node("AXWindow", AXTitle="Downloads", children=[btn("Back", 10, 10)]), AppInfo(3, "Finder"))
    s.open_menus = lambda app: [menu]
    labels = [e.label for e in mac.read_window(s).elements]
    assert "Move to Trash" in labels and "Back" in labels
