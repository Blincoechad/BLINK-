"""Screen control: System Settings unblocked with a spoken yes for sensitive panes, editors and terminals that
ask before typing, fewer false blocks, system pop-ups that pause the job, refusals that say what to do.
Everything runs on a fake Mac."""
import dataclasses
import json

import pytest

from blink.control import mac, session
from blink.control.mac import AppInfo, describe_dialog, settings_place
from blink.control.safety import (Policy, canonical_app_name, editor_yes, needs_yes, readback,
                                  settings_pane_kind)
from tests.test_control_hands import FakeSystem, controller, form_window
from tests.test_control_mac import Node, btn
from tests.test_control_session import Rig

@pytest.fixture(autouse=True)
def _no_leftover_job():
    session._current = None
    yield
    session._current = None


SETTINGS = AppInfo(30, "System Settings", "com.apple.systempreferences")
S = "System Settings"


def settings_window(section, title, *controls):
    row = Node("AXRow", actions=(), children=[Node("AXStaticText", actions=(), AXValue=section)])
    sidebar = Node("AXOutline", actions=(), AXDescription="Sidebar", AXSelectedRows=[row] if section else [],
                   children=[row])
    return Node("AXWindow", AXTitle=title, children=[
        Node("AXSplitGroup", actions=(), children=[sidebar, Node("AXGroup", actions=(), children=list(controls))])])


def toggle(label, value, x=400, y=300):
    return Node("AXCheckBox", AXTitle=label, AXValue=value, AXPosition=(x, y), AXSize=(36, 16))


# ---------------------------------------------------------------------------- 1. System Settings is unblocked
@pytest.mark.parametrize("allowed", [["*"], ["System Settings"], ["Settings"], ["System Preferences"]])
def test_system_settings_is_allowed(allowed):
    assert Policy(allowed).classify(SETTINGS, "Displays").kind == "allowed"
    assert Policy(allowed).classify(AppInfo(-1, "System Settings")).kind == "allowed"


def test_settings_alias_opens_the_real_app():
    for said in ("Settings", "settings", "System Preferences", "System Settings"):
        assert canonical_app_name(said) == "System Settings"
        s = FakeSystem(form_window(), AppInfo(7, "TextEdit"))
        c = controller(s, allowed=("*",))
        r = c.open_app(said)
        assert r.ok and s.events == [("open", "System Settings")] and r.text == "Opened System Settings."
    assert canonical_app_name("Calculator") == "Calculator"


def test_open_app_waits_for_the_real_app_name():
    s = FakeSystem(form_window(), AppInfo(7, "TextEdit"))
    s.open_app = lambda name: s.events.append(("open", name)) or True       # nothing comes to the front
    r = controller(s, allowed=("*",)).open_app("Settings")
    assert not r.ok and "TextEdit is still in front" in r.text


def test_reads_the_sidebar_section_and_the_pane():
    s = FakeSystem(settings_window("Privacy & Security", "Accessibility"), SETTINGS)
    assert settings_place(s, SETTINGS) == ("Privacy & Security", "Accessibility")
    s.win = settings_window("", "Displays")
    assert settings_place(s, SETTINGS) == ("", "Displays")


@pytest.mark.parametrize("label,role", [("Displays", "AXStaticText"), ("Sound", "AXStaticText"),
                                        ("Privacy & Security", "AXStaticText"), ("Back", "AXButton"),
                                        ("Forward", "AXMenuButton"), ("Search", "AXButton"),
                                        ("Location Services, 15", "AXButton"), ("Software Update", "AXButton"),
                                        ("Files & Folders, 44 apps", "AXButton"), ("Sharing", "AXButton")])
def test_moving_around_settings_never_asks(label, role):
    for section, pane in (("Displays", "Displays"), ("Privacy & Security", "Privacy & Security"),
                          ("General", "General"), ("", "Something new")):
        assert needs_yes(S, label=label, role=role, section=section, pane=pane) == "", (label, section)


@pytest.mark.parametrize("section,label,role,value", [
    ("Displays", "Main display", "AXPopUpButton", ""), ("Displays", "", "AXCheckBox", "0"),
    ("Sound", "Output volume", "AXSlider", "50"), ("Sound", "Play sound on startup", "AXCheckBox", "1"),
    ("Appearance", "Dark", "AXButton", ""), ("Wallpaper", "Sequoia", "AXButton", ""),
    ("Desktop & Dock", "Automatically hide and show the Dock", "AXCheckBox", "0"),
    ("Bluetooth", "Bluetooth", "AXCheckBox", "1"), ("Wi‑Fi", "Wi‑Fi", "AXCheckBox", "0"),
])
def test_ordinary_settings_need_no_yes(section, label, role, value):
    assert needs_yes(S, label=label, role=role, value=value, section=section, pane=section) == ""


def test_ordinary_panes_still_ask_for_the_usual_risky_words():
    assert needs_yes(S, label="Forget This Device…", role="AXButton", section="Bluetooth", pane="Bluetooth")


# ---------------------------------------------------------------------------- 2. sensitive panes ask
SENSITIVE = [("Privacy & Security", "Privacy & Security"), ("Privacy & Security", "Accessibility"),
             ("Privacy & Security", "FileVault"), ("Touch ID & Password", "Touch ID & Password"),
             ("Lock Screen", "Lock Screen"), ("Users & Groups", "Users & Groups"),
             ("Chad Blincoe, Apple Account", "Apple Account"), ("Chad Blincoe, Apple Account", "iCloud"),
             ("General", "Sharing"), ("General", "Login Items & Extensions"), ("VPN", "VPN"),
             ("Network", "Filters"), ("Network", "Firewall"), ("Wallet & Apple Pay", "Wallet & Apple Pay"),
             ("General", "Software Update"), ("General", "Transfer or Reset")]


@pytest.mark.parametrize("section,pane", SENSITIVE)
def test_changing_a_sensitive_pane_asks_but_opening_it_does_not(section, pane):
    assert settings_pane_kind(section, pane) == "sensitive"
    for label, role in (("", "AXCheckBox"), ("Allow", "AXCheckBox"), ("Automatic updates", "AXPopUpButton"),
                        ("Some option", "AXRadioButton"), ("+", "AXButton")):
        why = needs_yes(S, label=label, role=role, value="1", section=section, pane=pane)
        assert why and (pane in why or section in why), (section, pane, label)
    assert needs_yes(S, label=pane, role="AXStaticText", section=section, pane=pane) == ""
    assert needs_yes(S, label="Back", role="AXButton", section=section, pane=pane) == ""


def test_a_toggle_named_filevault_or_terminal_asks_because_of_the_pane():
    # The label alone looks harmless: it's the pane that makes it sensitive.
    assert needs_yes("Calculator", label="FileVault", role="AXCheckBox") == ""
    why = needs_yes(S, label="FileVault", role="AXCheckBox", value="0", section="Privacy & Security",
                    pane="FileVault")
    assert "Privacy & Security > FileVault" in why
    assert needs_yes(S, label="Terminal", role="AXCheckBox", value="0", section="Privacy & Security",
                     pane="Full Disk Access")


@pytest.mark.parametrize("section,pane", [("", ""), ("", "Accessibility"), ("Mystery", "Mystery"),
                                          ("Displays", "Some new sub-pane")])
def test_an_unidentified_pane_asks_before_any_change(section, pane):
    assert settings_pane_kind(section, pane) == "unknown"
    why = needs_yes(S, label="Enable", role="AXCheckBox", value="0", section=section, pane=pane)
    assert "can't tell which System Settings pane" in why
    assert needs_yes(S, label="Back", role="AXButton", section=section, pane=pane) == ""     # moving is fine


def test_keys_in_sensitive_panes():
    sec = dict(section="Privacy & Security", pane="FileVault")
    assert "space toggles" in needs_yes(S, keys="space", focused_role="AXCheckBox", **sec)
    assert needs_yes(S, keys="return", focused_role="AXButton", **sec)
    assert needs_yes(S, keys="tab", focused_role="AXCheckBox", **sec) == ""
    assert needs_yes(S, keys="return", focused_role="AXTextField", focused_label="Search", **sec) == ""
    assert needs_yes(S, keys="space", focused_role="AXCheckBox", section="Sound", pane="Sound") == ""


def test_turning_wifi_off_asks_turning_it_on_does_not():
    on, off = "1", "0"
    for app, sec in ((S, dict(section="Wi‑Fi", pane="Wi‑Fi")), ("Control Center", {})):
        assert "cut me off from my brain" in needs_yes(app, label="Wi‑Fi", role="AXCheckBox", value=on, **sec)
        assert needs_yes(app, label="Wi‑Fi", role="AXCheckBox", value=off, **sec) == ""
    assert needs_yes("Control Center", label="Turn Wi-Fi Off", role="AXMenuItem")


def wifi_window(value):
    return settings_window("Wi‑Fi", "Wi‑Fi", toggle("Wi‑Fi", value))


def test_typing_in_settings_search_is_free_but_other_fields_in_sensitive_panes_ask(tmp_path, cfg):
    ccfg = dataclasses.replace(cfg, screen_control=True, screen_control_apps=["*"])
    field = Node("AXTextField", actions=(), AXTitle="Computer name", AXPosition=(400, 200), AXSize=(200, 22))
    search = Node("AXTextField", actions=(), AXTitle="Search", AXPosition=(10, 60), AXSize=(200, 22))
    rig = Rig(tmp_path, ccfg, settings_window("General", "Sharing", field, search), SETTINGS, [])
    job = session.ControlJob("x", ccfg, **rig.kwargs())
    job.ctrl = rig.factory(job.policy, type("M", (), {"check": lambda self: None})())
    job.ctrl.read()
    num = {e.label: e.index for e in job.ctrl.snapshot.elements}
    q, _, _ = job._yes_gate("type_text", {"text": "Chad's Mac", "element": num["Computer name"]})
    assert "General > Sharing" in q
    q, _, _ = job._yes_gate("type_text", {"text": "displays", "element": num["Search"]})
    assert q == ""


# ---------------------------------------------------------------------------- Update Now: ask once, then click
@pytest.fixture
def scfg(cfg):
    return dataclasses.replace(cfg, screen_control=True, screen_control_max_actions=25, screen_control_max_seconds=60,
                               screen_control_apps=["*"])


async def test_update_now_asks_once_then_clicks_after_yes(tmp_path, scfg):
    win = settings_window("General", "Software Update", btn("Update Now", 500, 400))
    rig = Rig(tmp_path, scfg, win, SETTINGS, [
        {"calls": [{"tool": "read_window"}, {"tool": "click", "label": "Update Now"}], "final": "unused"},
        {"calls": [], "final": "Update Now is clicked."}])
    r = await session.operate("click Update Now in Settings", scfg, **rig.kwargs())
    assert r.kind == "confirm" and "'Update Now'" in r.question and "Software Update" in r.question
    assert ("press", "Update Now") not in rig.sys.events
    r2 = await session.resume_current()
    assert (r2.kind, r2.text) == ("done", "Update Now is clicked.")
    assert rig.sys.events.count(("press", "Update Now")) == 1


async def test_update_now_no_means_nothing_is_clicked(tmp_path, scfg):
    win = settings_window("General", "Software Update", btn("Update Now", 500, 400))
    rig = Rig(tmp_path, scfg, win, SETTINGS, [
        {"calls": [{"tool": "read_window"}, {"tool": "click", "label": "Update Now"}], "final": "unused"}])
    r = await session.operate("click Update Now in Settings", scfg, **rig.kwargs())
    assert r.kind == "confirm"
    await session.cancel_current()
    assert not [e for e in rig.sys.events if e[0] in ("press", "click")]


async def test_opening_privacy_and_security_does_not_ask(tmp_path, scfg):
    sidebar_item = Node("AXStaticText", actions=(), AXValue="Privacy & Security", AXPosition=(20, 300),
                        AXSize=(120, 32))
    win = settings_window("Displays", "Displays", sidebar_item)
    rig = Rig(tmp_path, scfg, win, AppInfo(5, "TextEdit"), [
        {"calls": [{"tool": "open_app", "args": {"app": "Settings"}}, {"tool": "read_window"},
                   {"tool": "click", "label": "Privacy & Security"}], "final": "Privacy & Security is open."}])
    r = await session.operate("open Privacy and Security", scfg, **rig.kwargs())
    assert (r.kind, r.text) == ("done", "Privacy & Security is open.")
    assert ("open", "System Settings") in rig.sys.events
    assert [e for e in rig.sys.events if e[0] == "click"], "the sidebar row was clicked"


async def test_wifi_off_pauses_for_a_yes(tmp_path, scfg):
    rig = Rig(tmp_path, scfg, wifi_window(1), SETTINGS, [
        {"calls": [{"tool": "read_window"}, {"tool": "click", "label": "Wi‑Fi"}], "final": "unused"}])
    r = await session.operate("turn off wifi", scfg, **rig.kwargs())
    assert r.kind == "confirm" and "Wi-Fi" in r.question
    assert not [e for e in rig.sys.events if e[0] in ("press", "click")]
    await session.cancel_current()


# ---------------------------------------------------------------------------- password prompts and pop-ups
async def test_password_prompt_pauses_and_carries_on_after_he_finishes(tmp_path, scfg):
    win = settings_window("Displays", "Displays", btn("Night Shift…", 500, 400))
    rig = Rig(tmp_path, scfg, win, SETTINGS, [
        {"calls": [{"tool": "read_window"}, {"tool": "click", "label": "Night Shift…"}], "final": "unused"},
        {"calls": [{"tool": "read_window"}], "final": "Night Shift is open."}])
    rig.sys.dialog = "SecurityAgent"
    r = await session.operate("open night shift", scfg, **rig.kwargs())
    assert r.kind == "confirm"
    assert "password or Touch ID" in r.question and "SecurityAgent" in r.question
    assert "finish that step yourself" in r.question
    assert not [e for e in rig.sys.events if e[0] in ("press", "click", "type", "key")]
    r2 = await session.resume_current()                     # he says yes, but the prompt is still up
    assert r2.kind == "confirm" and "still showing" in r2.question
    rig.sys.dialog = ""                                     # he finished it
    r3 = await session.resume_current()
    assert (r3.kind, r3.text) == ("done", "Night Shift is open.")
    assert "did NOT run" in rig.runs()[1]["prompt"]
    assert ("press", "Night Shift…") not in rig.sys.events, "the blocked step isn't re-run blindly"


def test_popups_say_whose_they_are_and_what_to_do():
    s = FakeSystem(form_window(), AppInfo(7, "TextEdit"))
    s.dialog = "UserNotificationCenter"
    s.dialog_title = lambda owner: "Disk Not Ejected Properly"
    c = controller(s)
    c.read()
    r = c.click(element=3)
    assert not r.ok and r.dialog
    assert "UserNotificationCenter" in r.text and "Disk Not Ejected Properly" in r.text
    assert "Please deal with it" in r.text and not s.events
    assert "password" in describe_dialog("coreautha") and "yourself" in describe_dialog("coreautha")


def test_never_types_into_the_mac_password_prompt():
    assert Policy(["*"]).classify(AppInfo(3, "SecurityAgent", "com.apple.SecurityAgent")).kind == "blocked"
    s = FakeSystem(form_window(), AppInfo(3, "SecurityAgent", "com.apple.SecurityAgent"))
    r = controller(s, allowed=("*",)).type_text("hunter2")
    assert not r.ok and "never type your Mac password" in r.text and not s.events


# ---------------------------------------------------------------------------- 3. editors and terminals
TERMINAL = AppInfo(8, "Terminal", "com.apple.Terminal")


def editor_window():
    return Node("AXWindow", AXTitle="zsh", children=[
        Node("AXTextArea", actions=(), AXTitle="shell", AXPosition=(100, 100), AXSize=(600, 400)),
        btn("Run", 20, 20), btn("Split pane", 80, 20)])


def test_editors_read_scroll_and_click_but_typing_keys_and_run_ask():
    assert Policy(["*"]).classify(TERMINAL).kind == "editor"
    assert editor_yes("Terminal", "type_text", text="ls -la\n") == \
        "I'd type 'ls -la' and press Return, which may run it into Terminal"
    assert editor_yes("Terminal", "press_keys", keys="cmd+k") == "I'd press cmd+k in Terminal"
    assert "may run, build" in editor_yes("Xcode", "click", label="Run")
    assert "may run, build" in editor_yes("Code", "click", label="Start Debugging")
    assert editor_yes("Code", "click", label="Explorer") == ""
    s = FakeSystem(editor_window(), TERMINAL)
    c = controller(s, allowed=("*",))
    assert c.read().ok and c.scroll("down", 3, element=1).ok and c.click(element=3).ok   # "Split pane"


def test_readback_is_cut_when_long():
    out = readback("x" * 400)
    assert out.startswith("'xxx") and "240 more characters" in out


async def test_typing_in_a_terminal_reads_back_and_never_logs_the_text(tmp_path, scfg, caplog):
    import logging
    caplog.set_level(logging.INFO)
    rig = Rig(tmp_path, scfg, editor_window(), TERMINAL, [
        {"calls": [{"tool": "read_window"}, {"tool": "click", "label": "shell"},
                   {"tool": "type_text", "args": {"text": "echo topsecret\n"}}], "final": "unused"},
        {"calls": [], "final": "Done."}])
    rig.sys.focused = rig.sys.win.kids[0]
    r = await session.operate("run echo in terminal", scfg, **rig.kwargs())
    assert r.kind == "confirm" and r.private
    assert "I'd type 'echo topsecret' and press Return" in r.question
    assert not [e for e in rig.sys.events if e[0] == "type"]
    assert "topsecret" not in caplog.text and "(type_text, 15 characters)" in caplog.text
    r2 = await session.resume_current()
    assert r2.kind == "done" and [e for e in rig.sys.events if e[0] == "type"]
    assert all("topsecret" not in json.dumps(a) for _, a, _ in rig.logged)


async def test_run_button_in_an_editor_asks(tmp_path, scfg):
    rig = Rig(tmp_path, scfg, editor_window(), AppInfo(9, "Xcode", "com.apple.dt.Xcode"), [
        {"calls": [{"tool": "read_window"}, {"tool": "click", "label": "Run"}], "final": "unused"}])
    r = await session.operate("run the app", scfg, **rig.kwargs())
    assert r.kind == "confirm" and "'Run' in Xcode may run" in r.question
    assert ("press", "Run") not in rig.sys.events
    await session.cancel_current()


async def test_private_readback_stays_out_of_turn_logs(tmp_path, cfg, tracker, monkeypatch):
    from blink import trace
    from blink.tools import screen_control
    from blink.tools.registry import ToolRegistry, registry
    from tests.fakes import tool_turn
    from tests.test_agent import Spoken, make_agent
    monkeypatch.setattr(screen_control.settings, "screen_control", True)

    async def operate(goal):
        q = "I'd type 'echo topsecret' into Terminal. Shall I go ahead, sir?"
        return session.JobResult("confirm", q, q, private=True)
    monkeypatch.setattr(session, "operate", operate)
    reg = ToolRegistry()
    for name in ("operate_mac", "operate_mac_resume", "operate_mac_cancel"):
        reg.register(registry.get(name))
    trace.configure(tmp_path / "turns.jsonl", enabled=True)
    trace.reset()
    agent, _, _ = make_agent(cfg, tracker, reg, [tool_turn("operate_mac", {"goal": "type it"})])
    out = Spoken()
    r = await agent.handle("type echo in terminal", out)
    assert r.awaiting_confirmation and "topsecret" in out[-1]            # he still hears the read-back
    assert "topsecret" not in (tmp_path / "turns.jsonl").read_text()


# ---------------------------------------------------------------------------- 4. no more false blocks
@pytest.mark.parametrize("a,title", [
    (AppInfo(1, "Gemini", "com.google.GeminiMacOS"), "Gemini"),
    (AppInfo(2, "Spotify", "com.spotify.client"), "Discover Weekly"),
    (AppInfo(3, "Maps", "com.apple.Maps"), "Regions near Lakeland"),
    (AppInfo(4, "Notes", "com.apple.Notes"), "Ally's birthday, chase the kids, Exodus notes"),
    (AppInfo(5, "Preview", "com.apple.Preview"), "Kraken - sea monster.pdf"),
    (AppInfo(6, "Pages", "com.apple.iWork.Pages"), "Trading card collection"),
    (AppInfo(7, "Discover Trading Cards"), ""), (AppInfo(8, "Chase Game"), ""), (AppInfo(9, "Exodus"), ""),
    (AppInfo(10, "High Fidelity"), ""),
])
def test_common_words_no_longer_block(a, title):
    assert Policy(["*"]).classify(a, title).kind == "allowed"


def test_google_gemini_works_in_a_browser_but_the_gemini_exchange_does_not():
    p = Policy(["*"])
    assert p.classify(AppInfo(1, "Safari"), "Gemini", "https://gemini.google.com/app").kind == "allowed"
    assert p.classify(AppInfo(1, "Safari"), "Gemini", "https://exchange.gemini.com/").kind == "blocked"
    assert p.classify(AppInfo(1, "Safari"), "Chase", "https://www.chase.com/").kind == "blocked"
    assert p.classify(AppInfo(1, "Safari"), "Chase", "https://en.wikipedia.org/wiki/Chase").kind == "allowed"


@pytest.mark.parametrize("a", [AppInfo(1, "1Password 8", "com.1password.1password"), AppInfo(2, "Keychain Access"),
                               AppInfo(3, "Passwords", "com.apple.Passwords"), AppInfo(4, "Robinhood"),
                               AppInfo(5, "Coinbase"), AppInfo(6, "Chase Mobile"), AppInfo(7, "PayPal"),
                               AppInfo(8, "Ledger Live"), AppInfo(9, "Bank of America")])
def test_real_password_and_finance_apps_stay_blocked(a):
    v = Policy(["*"]).classify(a)
    assert v.kind == "blocked" and "yourself" in v.reason


def test_settings_passwords_pane_stays_blocked():
    assert Policy(["*"]).classify(SETTINGS, "Passwords").kind == "blocked"


# ---------------------------------------------------------------------------- 5. refusals say why and what to do
def test_refusals_say_the_reason_and_what_to_do():
    s = FakeSystem(form_window(), AppInfo(9, "Keychain Access", "com.apple.keychainaccess"))
    c = controller(s, allowed=("*",))
    r = c.click(element=1)
    assert "off limits" in r.text and "yourself" in r.text
    s.app, s.locked = AppInfo(7, "TextEdit"), True
    assert "Unlock your Mac" in c.read().text
    s.locked, s.secure_input = False, True
    c.read()
    assert "Finish or close that password prompt" in c.type_text("x").text
    s.secure_input, s.app = False, None
    assert "Click the window" in c.read().text
    s.app = AppInfo(7, "TextEdit")
    c.read()
    email = next(e for e in c.snapshot.elements if e.label == "Email")
    s.focused = None
    s.focus = lambda el: True
    assert "Click into the field" in c.type_text("x").text or "couldn't confirm" in c.type_text("x", element=email.index).text


# ---------------------------------------------------------------------------- live-check fixes (2026-12-23)
async def test_yes_in_a_terminal_whose_title_keeps_changing_still_runs(tmp_path, scfg):
    """Claude Code and running commands rewrite Terminal's title constantly: that alone isn't 'changed'."""
    rig = Rig(tmp_path, scfg, editor_window(), TERMINAL, [
        {"calls": [{"tool": "read_window"}, {"tool": "press_keys", "args": {"keys": "ctrl+c"}}], "final": "unused"},
        {"calls": [], "final": "Stopped caffeinate."}])
    rig.sys.focused = rig.sys.win.kids[0]
    r = await session.operate("stop caffeinate in terminal", scfg, **rig.kwargs())
    assert r.kind == "confirm" and r.question.startswith("I'd press ctrl+c in Terminal")
    rig.sys.win.attrs["AXTitle"] = "✳ Claude Code — caffeinate -di — 158×57"      # title moved on by itself
    r2 = await session.resume_current()
    assert (r2.kind, r2.text) == ("done", "Stopped caffeinate.")
    assert [e for e in rig.sys.events if e[0] == "key"]


async def test_a_different_terminal_window_still_asks_again_without_repeating_itself(tmp_path, scfg):
    rig = Rig(tmp_path, scfg, editor_window(), TERMINAL, [
        {"calls": [{"tool": "read_window"}, {"tool": "press_keys", "args": {"keys": "ctrl+c"}}], "final": "unused"}])
    rig.sys.focused = rig.sys.win.kids[0]
    r = await session.operate("stop it", scfg, **rig.kwargs())
    assert r.kind == "confirm"
    for _ in range(2):                            # another Terminal window comes to the front, twice
        rig.sys.win = editor_window()
        rig.sys.focused = rig.sys.win.kids[0]
        again = await session.resume_current()
        assert again.kind == "confirm" and again.question.count("Something changed") == 1
    assert not [e for e in rig.sys.events if e[0] == "key"]
    await session.cancel_current()


def test_shortcuts_work_when_a_list_not_a_text_field_has_focus():
    """Finder at 13:19:46: cmd+option+w was refused because a file list had focus."""
    from tests.test_control_hands import controller
    win = Node("AXWindow", AXTitle="Downloads", children=[
        Node("AXOutline", actions=(), AXDescription="list view", AXPosition=(100, 100), AXSize=(400, 300))])
    s = FakeSystem(win, AppInfo(11, "Finder", "com.apple.finder"))
    s.focused = win.kids[0]
    c = controller(s, allowed=("*",))
    c.read()
    r = c.press_keys("cmd+option+w")
    assert r.ok and [e for e in s.events if e[0] == "key"]
    assert not c.type_text("hello").ok, "typing still needs a real text field"
