"""Tool registry + every tool module, with macOS commands captured instead of executed."""
import json
import sqlite3

import pytest

from blink.config import settings
from blink.tools import macos
from blink.tools.macos import CmdResult
from blink.tools.registry import load_all_tools

REG = load_all_tools()


class Calls(list):
    replies: dict


@pytest.fixture
def cmds(monkeypatch):
    """Capture every command; reply with scripted results (default: success, empty output)."""
    calls, replies = Calls(), {}

    async def fake(args, timeout=15.0, input_text=None):
        calls.append(args)
        joined = " ".join(args)
        for key, res in replies.items():
            if key in joined:
                return res(args) if callable(res) else res
        return CmdResult(0, "", "")

    monkeypatch.setattr(macos, "runner", fake)
    calls.replies = replies
    return calls


# ----------------------------------------------------------------- registry
def test_every_tool_has_valid_schema():
    assert len(REG.tools) >= 45
    for name, t in REG.tools.items():
        s = t.schema()["function"]
        assert s["name"] == name and s["description"]
        assert t.risk in ("safe", "confirm")
        for req in s["parameters"]["required"]:
            assert req in s["parameters"]["properties"], f"{name}: {req}"


def test_risky_tools_require_confirmation():
    for name in ("send_text", "place_call", "gmail_send", "calendar_create_event", "git_commit", "git_push",
                 "move_to_trash", "sleep_mac", "restart_mac", "dev_build"):
        assert REG.get(name).risk == "confirm", name
    for name in ("lookup_contact", "read_recent_texts", "gmail_read_thread", "gmail_list_unread", "read_clipboard"):
        assert REG.get(name).private, name


def test_unconfigured_integrations_hidden_from_model():
    names = REG.names()
    assert "gmail_list_unread" not in names or settings.google_token_path.exists()
    assert "github_repos" not in names or settings.github_token


async def test_actions_are_logged(cmds, tmp_path, monkeypatch):
    from blink.tools import registry as r
    monkeypatch.setattr(r, "ACTIONS_LOG", tmp_path / "actions.log")
    await REG.execute("open_app", {"app": "Safari"})
    entry = json.loads((tmp_path / "actions.log").read_text().splitlines()[-1])
    assert entry["tool"] == "open_app" and entry["ok"]


async def test_bad_arguments_dont_crash(cmds):
    out = await REG.execute("open_app", {"wrong": 1})
    assert not out.ok and "bad arguments" in out.content


# ----------------------------------------------------------------- mac
async def test_open_app(cmds):
    out = await REG.execute("open_app", {"app": "Visual Studio Code"})
    assert cmds[-1] == ["open", "-a", "Visual Studio Code"] and out.spoken == "Opening Visual Studio Code."


async def test_quit_asks_first_when_unsaved(cmds):
    cmds.replies["count (every document"] = CmdResult(0, "2", "")
    assert await REG.get("quit_app").needs_confirmation({"app": "TextEdit"})
    cmds.replies["count (every document"] = CmdResult(0, "0", "")
    assert not await REG.get("quit_app").needs_confirmation({"app": "TextEdit"})
    cmds.replies["count (every document"] = CmdResult(1, "", "doesn't understand")
    assert not await REG.get("quit_app").needs_confirmation({"app": "Spotify"})
    assert await REG.get("quit_app").needs_confirmation({"app": "Pages"})


async def test_quit_when_the_app_does_not_answer(cmds):
    """Can't tell = ask first, whatever the app. Apps with nothing to save skip the wait."""
    cmds.replies["count (every document"] = CmdResult(macos.TIMED_OUT, "", "timed out")
    quit_app = REG.get("quit_app")
    for app in ("Pages", "Terminal", "Some Unknown App"):
        assert await quit_app.needs_confirmation({"app": app}), app
    cmds.clear()
    for app in ("Spotify", "System Settings", "Settings"):
        assert not await quit_app.needs_confirmation({"app": app}), app
    assert cmds == []


async def test_applescript_injection_is_quoted(cmds):
    await REG.execute("focus_app", {"app": 'Evil" to do shell script "rm -rf ~'})
    assert 'application "Evil\\" to do shell script \\"rm -rf ~"' in cmds[-1][2]


async def test_volume_clamped(cmds):
    await REG.execute("set_volume", {"level": 250})
    assert cmds[-1] == ["osascript", "-e", "set volume output volume 100"]


async def test_window_snap_uses_system_events(cmds):
    cmds.replies["bounds of window of desktop"] = CmdResult(0, "0, 0, 1792, 1120", "")
    await REG.execute("move_window", {"position": "left", "app": "Safari"})
    assert "set size of front window to {896, 1095}" in cmds[-1][2]


async def test_permission_errors_explained(cmds):
    cmds.replies["System Events"] = CmdResult(1, "", "osascript is not allowed assistive access. (-1719)")
    out = await REG.execute("minimize_window", {"app": "Safari"})
    assert "Accessibility" in out.content


# ----------------------------------------------------------------- phone
CONTACTS = "Mom|_$!<Mobile>!$_|(863) 555-0100\n"


async def test_send_text_imessage(cmds):
    cmds.replies["tell application \"Contacts\""] = CmdResult(0, CONTACTS, "")
    out = await REG.execute("send_text", {"to": "Mom", "message": "On my way."}, confirmed=True)
    assert out.ok and out.spoken == "Sent to Mom, sir."
    script = cmds[-1][2]
    assert "service type = iMessage" in script and '"+18635550100"' in script and '"On my way."' in script


async def test_send_text_falls_back_to_sms(cmds):
    cmds.replies["service type = iMessage"] = CmdResult(1, "", "no iMessage")
    out = await REG.execute("send_text", {"to": "863-555-0100", "message": "hi"}, confirmed=True)
    assert out.ok and "service type = SMS" in cmds[-1][2]


async def test_send_text_ambiguous_asks_which(cmds):
    cmds.replies["tell application \"Contacts\""] = CmdResult(
        0, "Mike Lee|mobile|111-111-1111\nMike Ross|mobile|222-222-2222\n", "")
    out = await REG.execute("send_text", {"to": "Mike", "message": "yo"}, confirmed=True)
    assert not out.ok and "more than one number" in out.spoken
    assert not any("Messages" in " ".join(c) for c in cmds)


async def test_send_text_readback():
    text = REG.get("send_text").readback_text({"to": "Mom", "message": "On my way."})
    assert text == "Texting Mom: 'On my way.' Shall I send it, sir?"
    assert REG.get("send_text").readback_text({"to": "Dad", "message": "Call me"}) == "Texting Dad: 'Call me'. Shall I send it, sir?"


async def test_place_call_routes_through_tel(cmds):
    out = await REG.execute("place_call", {"to": "(863) 555-0100"}, confirmed=True)
    assert cmds[-1] == ["open", "tel://+18635550100"] and out.ok
    await REG.execute("place_call", {"to": "8635550100", "facetime": True}, confirmed=True)
    assert cmds[-1] == ["open", "facetime-audio://+18635550100"]


def test_read_messages_db(tmp_path):
    from blink.tools.phone import read_messages_db
    db = tmp_path / "chat.db"
    c = sqlite3.connect(db)
    c.executescript("""CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE message (ROWID INTEGER PRIMARY KEY, date INTEGER, is_from_me INTEGER, text TEXT,
                              attributedBody BLOB, handle_id INTEGER);
        INSERT INTO handle VALUES (1, '+18635550100');
        INSERT INTO message VALUES (1, 700000000000000000, 0, 'Dinner at 6?', NULL, 1);
        INSERT INTO message VALUES (2, 700000060000000000, 1, 'Sounds good', NULL, 1);""")
    c.commit()
    msgs = read_messages_db("%8635550100", 10, db)
    assert [m["text"] for m in msgs] == ["Dinner at 6?", "Sounds good"] and msgs[1]["from"] == "Chad"


def test_decode_attributed_body():
    from blink.tools.phone import decode_attributed_body
    blob = b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+\x05Hello\x86"
    assert decode_attributed_body(blob) == "Hello"


# ----------------------------------------------------------------- developer
async def test_create_html_project(tmp_path, monkeypatch, cmds):
    monkeypatch.setattr(settings, "projects_dir", tmp_path)
    out = await REG.execute("create_project", {"name": "My Portfolio", "template": "html"})
    folder = tmp_path / "my-portfolio"
    assert out.ok and (folder / "index.html").exists() and "My Portfolio" in (folder / "index.html").read_text()
    assert ["git", "init", "-q", str(folder)] in cmds


async def test_create_node_project(tmp_path, monkeypatch, cmds):
    monkeypatch.setattr(settings, "projects_dir", tmp_path)
    await REG.execute("create_project", {"name": "api", "template": "node"})
    assert json.loads((tmp_path / "api" / "package.json").read_text())["scripts"]["dev"]


async def test_trash_uses_finder_not_rm(tmp_path, cmds):
    f = tmp_path / "old.txt"
    f.write_text("x")
    await REG.execute("move_to_trash", {"path": str(f)}, confirmed=True)
    assert cmds[-1][0] == "osascript" and 'tell application "Finder" to delete' in cmds[-1][2]
    assert not any(c[0] == "rm" for c in cmds)


def test_resolve_project_fuzzy(tmp_path):
    from blink.tools.developer import resolve_project
    (tmp_path / "JobFisher").mkdir()
    assert resolve_project("job fisher", tmp_path).name == "JobFisher"


async def test_real_dev_server_lifecycle(tmp_path, monkeypatch):
    """Starts a real static server on a temp project, then stops it."""
    monkeypatch.setattr(settings, "projects_dir", tmp_path)
    from blink.tools import developer
    monkeypatch.setattr(developer, "SERVERS_FILE", tmp_path / "servers.json")
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "index.html").write_text("hi")
    monkeypatch.setattr(developer, "_dev_command", lambda f: ["python3", "-m", "http.server", "5599"])
    out = await REG.execute("start_dev_server", {"project": "site"})
    assert out.ok, out.content
    running = await REG.execute("list_dev_servers", {})
    assert "site" in running.content
    stop = await REG.execute("stop_dev_server", {"project": "site"})
    assert stop.ok


async def test_dev_build_reads_back_and_waits(tmp_path, monkeypatch, cfg, tracker):
    """A misheard sentence must not set Claude Code loose on his files."""
    from blink.brain import claude_code
    from tests.fakes import tool_turn
    from tests.test_agent import Spoken, make_agent
    monkeypatch.setattr(settings, "projects_dir", tmp_path)
    (tmp_path / "JobFisher").mkdir()
    jobs = []

    class Claude:
        def available(self):
            return True

        async def run_dev_task(self, instruction, folder):
            jobs.append((instruction, folder.name))
            return "Done."
    monkeypatch.setattr(claude_code, "ClaudeCodeProvider", Claude)
    job = {"project": "job fisher", "instruction": "Add a dark mode toggle."}
    for answer, ran in (("no", []), ("yes", [("Add a dark mode toggle.", "JobFisher")])):
        agent, _, _ = make_agent(cfg, tracker, REG, [], [tool_turn("dev_build", job)])
        out = Spoken()
        res = await agent.handle("refactor job fisher with a dark mode toggle", out)
        assert res.awaiting_confirmation and jobs == []
        assert out[-1] == "I'd have Claude work on JobFisher. The job: Add a dark mode toggle. Shall I start it, sir?"
        await agent.handle(answer, out)
        await __import__("asyncio").sleep(0.01)
        assert jobs == ran


def test_dev_build_readback_is_short_enough_to_hear(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "projects_dir", tmp_path)
    line = REG.get("dev_build").readback_text({"project": "shop", "instruction": "Build a page with a cart. " * 40})
    assert "a new project, shop" in line and "and some more detail" in line and len(line) < 340


# ----------------------------------------------------------------- integrations not configured
async def test_my_apps_not_configured_is_graceful():
    out = await REG.execute("budget_remaining", {})
    assert "isn't connected yet" in out.spoken


async def test_smart_home_not_configured_is_graceful():
    out = await REG.execute("lights", {"name": "desk lamp", "on": True})
    assert "Smart home isn't set up yet" in out.spoken
