"""Screen control, Phase 1 (eyes): the accessibility reader, run on a fake tree."""
import pytest

from blink.control import mac
from blink.control.mac import AppInfo, Limits, read_window


class Node:
    def __init__(self, role, children=(), actions=("AXPress",), **attrs):
        self.attrs = {"AXRole": role, **attrs}
        self.kids = list(children)
        self.acts = list(actions)


class FakeBackend:
    def __init__(self, window=None, app=AppInfo(42, "Calculator", "com.apple.calculator"), trusted=True):
        self.win, self.app, self._trusted = window, app, trusted
        self.read = []          # (node role, attribute names) — to check what was asked for

    def trusted(self, prompt=False):
        return self._trusted

    def focused_app(self):
        return self.app

    def app_by_name(self, name):
        return self.app if self.app and self.app.name.lower() == name.lower() else None

    def window(self, app):
        return self.win

    def attrs(self, el, names):
        self.read.append((el.attrs["AXRole"], tuple(names)))
        return {k: v for k, v in el.attrs.items() if k in names}

    def children(self, el):
        return el.kids

    def actions(self, el):
        return el.acts


def btn(label, x, y, **kw):
    return Node("AXButton", AXTitle=label, AXPosition=(x, y), AXSize=(40, 20), **kw)


def calculator():
    return Node("AXWindow", AXTitle="Calculator", children=[
        Node("AXGroup", actions=(), children=[
            Node("AXStaticText", actions=(), AXValue="\u200e2\u200e+\u200e2", AXPosition=(10, 10), AXSize=(100, 20)),
            Node("AXGroup", actions=(), children=[btn("2", 10, 60), btn("Add", 60, 60), btn("Equals", 110, 60)]),
        ]),
        Node("AXButton", AXSubrole="AXCloseButton", AXHelp="this closes it", AXPosition=(2, 2), AXSize=(16, 16)),
    ])


def test_lists_controls_in_screen_order_with_positions():
    snap = read_window(FakeBackend(calculator()))
    lines = snap.text().splitlines()
    assert lines[0] == 'App: Calculator | Window: "Calculator"'
    assert [e.label for e in snap.elements] == ["close window", "2+2", "2", "Add", "Equals"]
    assert [e.index for e in snap.elements] == [1, 2, 3, 4, 5]
    add = snap.elements[3]
    assert add.line() == '[4] AXButton "Add" @ (60, 60) 40x20  press'
    assert add.center == (80, 70)
    assert not any(e.role == "AXGroup" for e in snap.elements)       # containers are walked, not listed


def test_secure_field_value_is_never_shown():
    win = Node("AXWindow", children=[
        Node("AXTextField", AXSubrole="AXSecureTextField", AXTitle="Password", AXValue="hunter2",
             AXPosition=(0, 0), AXSize=(100, 20)),
        Node("AXTextField", AXTitle="Username", AXValue="chad", AXPosition=(0, 30), AXSize=(100, 20)),
    ])
    snap = read_window(FakeBackend(win))
    pw, user = snap.elements
    assert pw.secure and not pw.typable and pw.value == ""
    assert "hunter2" not in snap.text() and "(secure)" in pw.line()
    assert user.typable and user.value == "chad"


def test_no_permission_no_app_no_window():
    assert "Accessibility permission" in read_window(FakeBackend(calculator(), trusted=False)).error
    assert read_window(FakeBackend(calculator(), app=None)).error == "no app is in front"
    snap = read_window(FakeBackend(None))
    assert snap.error == "Calculator has no open window" and "can't read the window" in snap.text()


def test_breadth_first_keeps_toolbar_when_a_long_sidebar_hits_the_cap():
    sidebar = Node("AXOutline", actions=(), children=[
        Node("AXRow", actions=(), children=[Node("AXCell", actions=(), children=[
            btn(f"calendar {i}", 0, 100 + i * 30)])]) for i in range(50)])
    toolbar = Node("AXToolbar", actions=(), children=[
        Node("AXRadioGroup", actions=(), children=[
            Node("AXRadioButton", AXTitle=t, AXValue=int(t == "Month"), AXPosition=(400 + i * 60, 10), AXSize=(60, 30))
            for i, t in enumerate(["Day", "Week", "Month", "Year"])])])
    snap = read_window(FakeBackend(Node("AXWindow", children=[Node("AXSplitGroup", actions=(), children=[
        Node("AXScrollArea", actions=(), children=[sidebar])]), toolbar])), limits=Limits(max_elements=10))
    labels = [e.label for e in snap.elements]
    assert labels[:4] == ["Day", "Week", "Month", "Year"]
    assert snap.elements[2].value == "1"
    assert "over 10 elements" in snap.truncated and "list cut short" in snap.text()


def test_time_and_depth_limits():
    ticks = iter(range(100))
    deep = btn("deep", 0, 0)
    for _ in range(30):
        deep = Node("AXGroup", actions=(), children=[deep])
    snap = read_window(FakeBackend(Node("AXWindow", children=[deep])), limits=Limits(max_depth=5))
    assert not snap.elements and "deeper than 5" in snap.truncated
    slow = read_window(FakeBackend(calculator()), limits=Limits(max_seconds=2), clock=lambda: next(ticks))
    assert "took over" in slow.truncated


def test_noise_is_dropped():
    win = Node("AXWindow", children=[
        Node("AXRow", actions=(), AXPosition=(0, 0), AXSize=(200, 30), children=[
            Node("AXStaticText", actions=(), AXIdentifier="calendarlist-title-field:iCloud", AXValue="iCloud",
                 AXPosition=(5, 5), AXSize=(100, 16))]),
        Node("AXButton", AXTitle="hidden", AXPosition=(0, 0), AXSize=(0, 0)),
        Node("AXStaticText", actions=(), AXPosition=(0, 50), AXSize=(10, 10)),      # empty text
    ])
    snap = read_window(FakeBackend(win))
    assert [(e.role, e.label, e.value) for e in snap.elements] == [("AXStaticText", "iCloud", "")]


def test_long_labels_are_cut_and_empty_window_hints_screenshot():
    win = Node("AXWindow", children=[btn("x" * 200, 0, 0)])
    assert len(read_window(FakeBackend(win)).elements[0].label) == 80
    assert "a screenshot may help" in read_window(FakeBackend(Node("AXWindow"))).text()


def test_cli_inspect(monkeypatch, capsys):
    fake = FakeBackend(calculator())
    monkeypatch.setattr(mac, "MacBackend", lambda: fake)
    monkeypatch.setattr(mac, "permission_report", lambda b: {"accessibility": True, "screen_recording": True})
    assert mac.main(["--inspect", "--app", "Calculator"]) == 0
    out = capsys.readouterr().out
    assert '"Equals"' in out and "5 elements" in out
    assert mac.main(["--inspect", "--app", "Notes"]) == 3


def test_cli_without_permission_explains(monkeypatch, capsys):
    monkeypatch.setattr(mac, "MacBackend", lambda: FakeBackend(calculator(), trusted=False))
    monkeypatch.setattr(mac, "permission_report", lambda b: {"accessibility": False, "screen_recording": None})
    assert mac.main(["--inspect"]) == 2
    out = capsys.readouterr().out
    assert "Accessibility is off" in out and "OFF" in out


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS only")
def test_real_backend_loads():
    b = mac.MacBackend()
    assert isinstance(b.trusted(), bool)
