"""Screen vision: trigger phrases, capture, Claude Code / API answers, and the agent's screen path."""
import dataclasses
import json
import os
import stat

import httpx
import pytest

from blink.vision import ScreenCaptureError, ScreenVision, capture_screens, is_screen_question
from tests.test_agent import Spoken, make_agent


@pytest.mark.parametrize("text", [
    "on my screen what does this error mean",
    "Hey Blink, on my screen, which of these jobs pays more?",
    "what's this button on the screen do",
    "can you look at my screen and tell me what's wrong",
    "what am I looking at",
    "summarise the article on my left monitor",
    "what's on my screen",
    # Chad's own phrasings from the voice log
    "Can you view my screen?",
    "Okay, so I allowed it. Are you able to view my screen now?",
    "Can you see what's on my screen right now?",
    "What's the code for that's viewed on my screen right now? What's the code on my screen for?",
    "read the email on my right monitor",
])
def test_screen_questions(text):
    assert is_screen_question(text)


@pytest.mark.parametrize("text", [
    "what time is it",
    "take a screenshot",
    "snap Safari to the left on my screen",
    "open Chrome on my second monitor",
    "move this window to the other monitor",
    "lock the screen",
    "lock my screen",
    "make my screen brighter",
    "turn off my monitor",
    "can you take a screenshot of my screen",
    "put Safari on the left monitor",
])
def test_not_screen_questions(text):
    assert not is_screen_question(text)


async def test_capture_one_file_per_monitor_and_shrinks(tmp_path):
    calls = []

    async def run(cmd):
        calls.append(cmd)
        if cmd[0] == "screencapture":
            for f in cmd[4:6]:              # pretend there are two monitors
                open(f, "wb").write(b"png")
        elif cmd[0] == "sips":
            open(cmd[-1], "wb").write(b"jpg")
        return 0, ""

    (tmp_path / "screen-9.jpg").write_bytes(b"old")
    shots = await capture_screens(tmp_path, 1200, run=run)
    assert [p.name for p in shots] == ["screen-1.jpg", "screen-2.jpg"]
    assert calls[0][:4] == ["screencapture", "-x", "-t", "png"] and len(calls[0]) == 4 + 6
    assert "-Z" in calls[1] and "1200" in calls[1]
    assert not (tmp_path / "screen-9.jpg").exists() and not list(tmp_path.glob("*.png"))


async def test_capture_without_permission_raises(tmp_path):
    async def run(cmd):
        return 1, "could not create image from display"

    with pytest.raises(ScreenCaptureError):
        await capture_screens(tmp_path, run=run)


def fake_claude(tmp_path, result="That's a missing semicolon on line 12, sir.", is_error=False):
    """A stand-in `claude` binary: records its args, cwd and stdin, prints a JSON result."""
    log = tmp_path / "claude_call.json"
    script = tmp_path / "claude"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"json.dump({{'args': sys.argv[1:], 'cwd': os.getcwd(), 'stdin': sys.stdin.read()}}, open({str(log)!r}, 'w'))\n"
        f"print(json.dumps({{'type': 'result', 'is_error': {is_error!r}, 'result': {result!r}, "
        "'usage': {'input_tokens': 10, 'output_tokens': 5}}))\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script, log


def fake_capture(tmp_path, n=2):
    async def capture(out_dir, max_px):
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = []
        for i in range(1, n + 1):
            p = out_dir / f"screen-{i}.jpg"
            p.write_bytes(b"\xff\xd8jpeg")
            paths.append(p)
        return paths
    return capture


async def test_claude_code_reads_the_screenshots(cfg, tracker, tmp_path):
    script, log = fake_claude(tmp_path)
    c = dataclasses.replace(cfg, claude_code_path=str(script), brain="claude_first")
    vision = ScreenVision(c, tracker, capture=fake_capture(tmp_path))
    reply, provider = await vision.answer("on my screen what's this error", "You are BLINK.")
    assert provider == "claude_code" and "semicolon" in reply
    call = json.loads(log.read_text())
    args = call["args"]
    assert args[args.index("--tools") + 1] == "Read" and args[args.index("--allowedTools") + 1] == "Read"
    assert "Looking at his screen" in args[args.index("--system-prompt") + 1]
    assert os.path.realpath(call["cwd"]) == os.path.realpath(tmp_path / "screen")
    assert "screen-1.jpg" in call["stdin"] and "screen-2.jpg" in call["stdin"]
    assert "on my screen what's this error" in call["stdin"]


async def test_falls_back_to_api_when_claude_code_fails(cfg, tracker, tmp_path):
    script, _ = fake_claude(tmp_path, result="boom", is_error=True)
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"content": [{"type": "text", "text": "It's your bank balance, sir."}],
                                         "usage": {"input_tokens": 3000, "output_tokens": 12}})

    c = dataclasses.replace(cfg, claude_code_path=str(script), brain="claude_first",
                            anthropic_api_key="sk-test", daily_budget_usd=1.0)
    from blink.cost.tracker import CostTracker
    paid = CostTracker(tmp_path / "paid.db", c)
    vision = ScreenVision(c, paid, capture=fake_capture(tmp_path), transport=httpx.MockTransport(handler))
    reply, provider = await vision.answer("what's on my screen", "You are BLINK.")
    assert provider == "anthropic_api" and "bank balance" in reply
    content = sent[0]["messages"][0]["content"]
    assert [b["type"] for b in content].count("image") == 2
    assert content[1]["source"]["media_type"] == "image/jpeg"


async def test_capture_failure_explains_permission(cfg, tracker, tmp_path):
    async def capture(out_dir, max_px):
        raise ScreenCaptureError("denied")

    vision = ScreenVision(cfg, tracker, capture=capture)
    reply, provider = await vision.answer("what's on my screen", "")
    assert provider is None and "Screen and System Audio Recording" in reply


async def test_no_vision_brain(cfg, tracker, tmp_path):
    c = dataclasses.replace(cfg, claude_code_path=str(tmp_path / "nope"), anthropic_api_key="")
    vision = ScreenVision(c, tracker, capture=fake_capture(tmp_path))
    vision.claude_code.available = lambda: False
    reply, provider = await vision.answer("what's on my screen", "")
    assert provider is None and "nothing that can see" in reply


@pytest.fixture
def empty_reg():
    from blink.tools.registry import ToolRegistry
    return ToolRegistry()


async def test_agent_screen_path(cfg, tracker, empty_reg):
    agent, groq, cc = make_agent(cfg, tracker, empty_reg, [])
    asked = []

    async def reader(question, persona):
        asked.append((question, persona))
        return "That's a 404 from your dev server, sir.", "claude_code"

    agent.screen_reader = reader
    out = Spoken()
    res = await agent.handle("on my screen, why is this page broken?", out)
    assert asked and asked[0][0] == "on my screen, why is this page broken?" and "BLINK" in asked[0][1]
    assert out == ["Taking a look, sir.", "That's a 404 from your dev server, sir."]
    assert res.provider == "claude_code" and not groq.calls and not cc.calls
    last = agent.conversation.history()[-1]
    assert last["role"] == "assistant" and last["private"]


async def test_agent_without_screen_reader_uses_brain(cfg, tracker, empty_reg):
    from tests.fakes import text_turn
    agent, groq, _ = make_agent(cfg, tracker, empty_reg, [text_turn("I can't see screens, sir.")])
    out = Spoken()
    await agent.handle("what's on my screen", out)
    assert groq.calls


async def test_look_at_screen_tool_for_any_phrasing(cfg, tracker, tmp_path):
    from blink.tools.registry import ToolRegistry
    from blink.vision import register_screen_tool
    script, _ = fake_claude(tmp_path, result="You've got Safari open, sir.")
    c = dataclasses.replace(cfg, claude_code_path=str(script))
    reg = ToolRegistry()
    register_screen_tool(reg, ScreenVision(c, tracker, capture=fake_capture(tmp_path)), lambda: "You are BLINK.")
    t = reg.get("look_at_screen")
    assert t.category == "core" and t.private
    out = await reg.execute("look_at_screen", {"question": "anything open?"})
    assert out.ok and out.private and "Safari" in out.content
