"""Screen control: Safari's permission pop-ups. The sheet becomes the focused window and holds no page, so the
address comes from the window it belongs to. The fake tree copies a real one (Safari, 2026-12-24)."""
import dataclasses

import pytest

from blink.control import mac, session
from blink.control.mac import page_place, page_url, read_window
from blink.control.safety import is_decline, popup_question
from tests.test_control_hands import FakeSystem, controller
from tests.test_control_mac import FakeBackend, Node
from tests.test_control_session import Rig
from tests.test_control_web import SAFARI, page

GOOGLE = "https://www.google.com/search?q=Bike+Parts"
LOCATION = "\u201cgoogle.com\u201d would like to use your current location."
CAMERA = "\u201cgoogle.com\u201d would like to use your camera."
ASK = "google.com wants your location. Shall I click Allow, sir?"
DONT = "Don\u2019t Allow"


@pytest.fixture(autouse=True)
def _no_job():
    session._current = None
    yield
    session._current = None


def sheet(owner=None, text=LOCATION, via=("AXParent", "AXWindow"), role="AXSheet", kids=(), **attrs):
    s = Node(role, actions=(), AXPosition=(300, 200), AXSize=(280, 144), **attrs, children=[
        Node("AXStaticText", actions=(), AXValue=text, AXPosition=(320, 220), AXSize=(237, 34)),
        Node("AXCheckBox", AXTitle="Remember my decision for one day", AXValue=0, AXPosition=(320, 265), AXSize=(237, 18)),
        Node("AXButton", AXTitle=DONT, AXPosition=(315, 300), AXSize=(122, 30)),
        Node("AXButton", AXTitle="Allow", AXPosition=(445, 300), AXSize=(122, 30)), *kids])
    if owner is not None:
        s.attrs.update({k: owner for k in via})
        owner.kids.append(s)
    return s


def over(url=GOOGLE, **kw):
    return sheet(page(url, "Bike Parts - Google Search"), **kw)


def hands(win):
    s = FakeSystem(win, SAFARI)
    return s, controller(s, allowed=("*",))


def click(c, label):
    c.read()
    return c.click(element=next(e.index for e in c.snapshot.elements if e.label == label))


def job(tmp_path, cfg, win, *runs):
    c = dataclasses.replace(cfg, screen_control=True, screen_control_apps=["*"], screen_control_max_seconds=60)
    rig = Rig(tmp_path, c, win, SAFARI, list(runs))
    return rig, session.operate("allow the location pop-up", c, **rig.kwargs())


def clicks(label):
    return {"calls": [{"tool": "read_window"}, {"tool": "click", "label": label}], "final": "Allowed it."}


CARRY_ON = {"calls": [{"tool": "read_window"}], "final": "Carried on."}


def pressed(rig):
    return [e for e in rig.sys.events if e[0] in ("press", "click", "key", "type")]


# ---------------------------------------------------------------------------- whose pop-up is it?
@pytest.mark.parametrize("via", [("AXParent", "AXWindow"), ("AXParent",), ("AXWindow",)])
def test_address_comes_from_the_window_the_popup_belongs_to(via):
    s = FakeSystem(over(via=via), SAFARI)
    assert page_url(s, SAFARI) == GOOGLE
    snap = read_window(s)
    assert snap.url == GOOGLE and snap.popup.text == LOCATION
    assert "pop-up is in front" in mac.read_text(s)[1]


class Wrapped(FakeBackend):
    """Like macOS: every read returns a new, equal wrapper around the same element."""

    def attrs(self, el, names):
        out = super().attrs(el, names)
        return {k: Ref(v) if k in ("AXParent", "AXWindow") else v for k, v in out.items()}


class Ref:
    def __init__(self, node):
        self.node, self.attrs, self.kids = node, node.attrs, node.kids

    def __eq__(self, other):
        return isinstance(other, Ref) and self.node is other.node


def test_same_window_through_two_wrappers_is_still_one_window():
    assert page_url(Wrapped(over(), SAFARI), SAFARI) == GOOGLE       # what --inspect uses: no same_element


def test_a_sheet_on_a_sheet_still_finds_the_page():
    lower = over()
    assert page_url(FakeSystem(sheet(lower), SAFARI), SAFARI) == GOOGLE


def with_windows(s, main, windows):
    s.main_window, s.windows = (lambda a: main), (lambda a: windows)
    return s


def test_main_window_counts_only_when_it_is_the_only_one():
    dialog = sheet(role="AXWindow", AXSubrole="AXDialog")
    one, two = page(GOOGLE), page("https://example.com/")
    assert page_url(with_windows(FakeSystem(dialog, SAFARI), one, [dialog, one]), SAFARI) == GOOGLE
    assert page_url(with_windows(FakeSystem(dialog, SAFARI), one, [dialog, one, two]), SAFARI) == ""


def test_parent_and_window_that_disagree_are_not_guessed_between():
    s = sheet(page(GOOGLE), via=("AXParent",))
    s.attrs["AXWindow"] = page("https://example.com/")
    assert page_url(FakeSystem(s, SAFARI), SAFARI) == ""


def test_an_address_field_on_the_popup_is_not_the_address_bar():
    field = Node("AXTextField", actions=(), AXDescription="Email address", AXValue="example.com",
                 AXPosition=(320, 280), AXSize=(200, 20))
    assert page_url(FakeSystem(sheet(kids=[field]), SAFARI), SAFARI) == ""


def test_unknown_owner_is_refused_and_says_to_answer_it_yourself():
    s, c = hands(sheet())
    for r in (click(c, "Allow"), click(c, DONT), c.press_keys("return")):
        assert not r.ok and "answer the pop-up yourself" in r.text
        assert "address bar" not in r.text and "eload" not in r.text
    assert not s.events


@pytest.mark.parametrize("url", ["https://secure.chase.com/", "https://www.paypal.com/", "https://vault.bitwarden.com/"])
def test_blocked_site_behind_the_popup_is_refused_even_to_read(url):
    s, c = hands(over(url))
    r = c.read()
    assert not r.ok and "off limits" in r.text and c.snapshot is None
    assert not c.press_keys("return").ok and not s.events


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,<b>x</b>", "file:///etc/passwd"])
def test_bad_addresses_behind_the_popup_are_refused(url):
    s, c = hands(over(url))
    r = click(c, "Allow")
    assert not r.ok and "answer the pop-up yourself" in r.text and "pen an ordinary" not in r.text and not s.events


def test_normal_pages_and_other_apps_have_no_popup():
    s, c = hands(page())
    assert page_place(s, SAFARI) == ("https://en.wikipedia.org/wiki/Lakeland,_Florida", None)
    assert click(c, "Polk County").ok and s.events == [("press", "Polk County")]
    s2, c2 = hands(page(url=None, address_value=""))
    assert "can't read this page's address" in click(c2, "Polk County").text
    assert read_window(FakeSystem(sheet())).popup is None          # Calculator: not a browser


# ---------------------------------------------------------------------------- the question
@pytest.mark.parametrize("text,page_at,said", [
    (LOCATION, GOOGLE, "google.com wants your location."),
    ("Allow \u201cmeet.example.com\u201d to use your camera and microphone?", "https://meet.example.com/a",
     "meet.example.com wants your camera and microphone."),
    ("The website \u201cnews.example\u201d would like to send you notifications.", "https://www.news.example/",
     "news.example wants to send you notifications."),
    (LOCATION, "https://evil.example/", "A pop-up on evil.example says google.com wants your location."),
    ("\u201ccamera.example\u201d would like to do something.", "https://camera.example/",
     "A pop-up on camera.example says: \u201ccamera.example\u201d would like to do something."),
    ("Are you sure you want to leave this page?", GOOGLE,
     "A pop-up on google.com says: Are you sure you want to leave this page?"),
])
def test_question_names_the_site_and_what_it_wants(text, page_at, said):
    assert popup_question(text, page_at, "click Allow") == f"{said} Shall I click Allow, sir?"


def test_only_whole_decline_labels_are_free():
    assert is_decline(DONT) and is_decline("Don't Allow") and is_decline("Cancel")
    assert not any(map(is_decline, ("Allow", "Don\u2019t Save", "Cancel Subscription", "OK", "")))


# ---------------------------------------------------------------------------- whole jobs
async def test_allow_over_google_asks_then_works_after_a_yes(tmp_path, cfg):
    rig, run = job(tmp_path, cfg, over(), clicks("Allow"), CARRY_ON)
    r = await run
    assert (r.kind, r.question) == ("confirm", ASK) and not pressed(rig)
    r2 = await session.resume_current()
    assert r2.kind == "done" and pressed(rig) == [("press", "Allow")]


async def test_dont_allow_needs_no_yes(tmp_path, cfg):
    rig, run = job(tmp_path, cfg, over(), clicks(DONT))
    assert (await run).kind == "done" and pressed(rig) == [("press", DONT)]


@pytest.mark.parametrize("call,act", [
    ({"tool": "press_keys", "args": {"keys": "return"}}, "press return"),
    ({"tool": "press_keys", "args": {"keys": "tab space"}}, "press tab, space"),
    ({"tool": "click", "label": "Remember my decision for one day"}, "click Remember my decision for one day"),
])
async def test_other_ways_of_answering_ask_too(tmp_path, cfg, call, act):
    rig, run = job(tmp_path, cfg, over(), {"calls": [{"tool": "read_window"}, call], "final": "x"})
    r = await run
    assert (r.kind, r.question) == ("confirm", f"google.com wants your location. Shall I {act}, sir?")
    assert not pressed(rig)
    await session.cancel_current()


@pytest.mark.parametrize("win,why", [(lambda: over("https://secure.chase.com/"), "off limits"),
                                     (lambda: sheet(), "answer the pop-up yourself")])
async def test_blocked_or_unknown_page_is_refused_without_asking(tmp_path, cfg, win, why):
    calls = [{"tool": "read_window"}, {"tool": "press_keys", "args": {"keys": "return"}}]
    rig, run = job(tmp_path, cfg, win(), {"calls": calls, "final": "I couldn't."})
    assert (await run).kind == "done" and not pressed(rig)
    assert why in rig.calls()[-1]["text"]


async def test_a_different_popup_after_the_yes_asks_again_about_the_new_one(tmp_path, cfg):
    rig, run = job(tmp_path, cfg, over(), clicks("Allow"), CARRY_ON)
    await run
    rig.sys.win = over(text=CAMERA)                   # same place, same buttons, different request
    r = await session.resume_current()
    assert (r.kind, r.question) == ("confirm", "Something changed on screen since I asked. google.com wants your "
                                               "camera. Shall I click Allow, sir?")
    assert not pressed(rig)
    assert (await session.resume_current()).kind == "done" and pressed(rig) == [("press", "Allow")]


async def test_same_popup_but_the_page_moved_on_asks_again(tmp_path, cfg):
    win = over()
    rig, run = job(tmp_path, cfg, win, clicks("Allow"), CARRY_ON)
    await run
    win.attrs["AXParent"].kids[1].attrs["AXURL"] = "https://evil.example/"
    r = await session.resume_current()
    assert r.kind == "confirm" and "A pop-up on evil.example says google.com wants" in r.question and not pressed(rig)
    await session.cancel_current()


@pytest.mark.parametrize("after,note", [
    (lambda: page(GOOGLE), "is gone"), (lambda: over("https://secure.chase.com/"), "off limits"),
    (lambda: sheet(), "answer the pop-up yourself")])
async def test_popup_gone_blocked_or_unknown_after_the_yes_clicks_nothing(tmp_path, cfg, after, note):
    rig, run = job(tmp_path, cfg, over(), clicks("Allow"), CARRY_ON)
    await run
    rig.sys.win = after()
    r = await session.resume_current()
    assert r.kind == "done" and not pressed(rig)
    assert "did NOT run" in rig.runs()[1]["prompt"] and note in rig.runs()[1]["prompt"]
