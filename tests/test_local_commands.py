"""Simple commands done without the brain ("open Safari", "volume 40"), and everything that must not be."""
import dataclasses
from pathlib import Path

import httpx
import pytest

from blink import local_commands
from blink.agent import Agent, PendingAction
from blink.brain.router import BrainRouter
from blink.context import SituationalContext
from blink.events import EventBus
from blink.state import StateMachine
from blink.tools import files
from blink.tools.macos import CmdResult
from blink.tools.registry import ToolRegistry, load_all_tools, tool
from tests.fakes import ScriptedProvider, text_turn

ALLOWED = {"open_app", "find_and_open", "open_url", "set_volume"}
NO_APP = {"error": "I couldn't find an app"}


class World:
    """An agent with fake Mac tools. `apps` can be launched, `folders` maps a name to find_and_open's result."""

    def __init__(self, cfg, tracker, apps=("Safari", "Spotify", "Notes", "Google Chrome"), folders=None, turns=None):
        self.ran, self.folders = [], folders or {}
        reg = ToolRegistry()

        @tool("open_app", "", {"app": {"type": "string"}}, category="mac", reg=reg)
        async def open_app(app):
            self.ran.append(("open_app", app))
            return {"opened": app, "spoken": f"Opening {app}."} if app in apps else dict(NO_APP)

        @tool("find_and_open", "", {"name": {"type": "string"}}, category="mac", reg=reg)
        async def find_and_open(name, kind="any", exact=False):
            assert kind == "folder"
            self.ran.append(("find_and_open", name))
            return dict(self.folders.get(name) or {"error": "none", "spoken": f"I couldn't find {name}, sir."})

        @tool("open_url", "", {"url": {"type": "string"}}, category="mac", reg=reg)
        async def open_url(url):
            self.ran.append(("open_url", url))
            return {"opened": url}

        @tool("set_volume", "", {}, category="mac", reg=reg)
        async def set_volume(level=None, mute=None):
            self.ran.append(("set_volume", level if mute is None else mute))
            return {"ok": 1}

        @tool("send_text", "", {}, risk="confirm", category="phone", reg=reg)
        async def send_text():
            self.ran.append(("send_text", None))
            return {"spoken": "Sent, sir."}

        c = dataclasses.replace(cfg, local_commands=True, brain="claude_first")
        self.cc = ScriptedProvider("claude_code", turns or [text_turn("Which one, sir?")])
        router = BrainRouter(c, tracker, providers={"claude_code": self.cc, "groq": ScriptedProvider("groq", [])})
        ctx = SituationalContext(c, transport=httpx.MockTransport(lambda r: httpx.Response(500)))
        self.agent = Agent(router=router, tools=reg, context=ctx, cfg=c, tracker=tracker, bus=EventBus(),
                           state=StateMachine(EventBus()))
        self.said = []

    async def say(self, text):
        async def speak(s):
            self.said.append(s)
        return await self.agent.handle(text, speak)


HANDLED = {
    "Open Safari.": ("open_app", "Safari"),
    "open up Spotify": ("open_app", "Spotify"),
    "could you open Safari please": ("open_app", "Safari"),
    "Open the Notes app": ("open_app", "Notes"),
    "open my WebsiteBuild folder": ("find_and_open", "WebsiteBuild"),
    "Open my B_L_I_N_K folder.": ("find_and_open", "B_L_I_N_K"),
    "open apple.com": ("open_url", "https://apple.com"),
    "open YouTube": ("open_url", "https://www.youtube.com"),
    "set the volume to 30 percent": ("set_volume", 30),
    "Volume 40%.": ("set_volume", 40),
    "mute the sound": ("set_volume", True),
    "unmute the sound": ("set_volume", False),
    "open Chrome": ("open_app", "Google Chrome"),       # its real name, not a folder called "chrome"
}
FOLDERS = {n: {"opened": f"/x/{n}", "spoken": f"Opening {n}, sir."} for n in ("WebsiteBuild", "B_L_I_N_K")}


@pytest.mark.parametrize("text", HANDLED)
async def test_handled_without_ai(cfg, tracker, text):
    w = World(cfg, tracker, folders=FOLDERS)
    res = await w.say(text)
    assert w.ran == [HANDLED[text]] and w.cc.calls == []
    assert len(w.said) == 1 and res.tools_used == [HANDLED[text][0]]


@pytest.mark.parametrize("text", [
    "open Calendar and switch to week view", "Open Safari, then Mail", "open the first result", "open a new tab",
    "open a new window", "open the File menu", "open it", "open the latest file", "open YouTube in Chrome",
    "open my email from Mom", "click the first result", "scroll down", "press enter", "close all my windows",
    "quit Safari", "delete the budget folder", "text Mom I'm on my way", "volume 400", "make it louder",
    "mute the mic", "what time is it in Tokyo", "don't open Safari", "(door slams)", "",
])
def test_left_to_the_brain(text):
    assert local_commands.parse(text) is None


async def test_time_needs_no_ai(cfg, tracker):
    w = World(cfg, tracker)
    await w.say("What time is it?")
    assert w.cc.calls == [] and w.ran == [] and w.said[0].startswith("It's ")


async def test_unknown_app_tries_the_folder(cfg, tracker):
    w = World(cfg, tracker, folders=FOLDERS)
    await w.say("open WebsiteBuild")
    assert w.ran == [("open_app", "WebsiteBuild"), ("find_and_open", "WebsiteBuild")]
    assert w.said == ["Opening WebsiteBuild, sir."] and w.cc.calls == []


@pytest.mark.parametrize("found", [None, {"choices": [{"path": "/a"}, {"path": "/b"}], "count": 2}])
async def test_nothing_or_several_goes_to_claude_once(cfg, tracker, found):
    w = World(cfg, tracker, folders={"Zebra": found})
    await w.say("open Zebra")
    assert len(w.cc.calls) == 1 and w.said == ["Which one, sir?"]       # BLINK added nothing of its own
    msgs = w.cc.calls[0]["messages"]
    assert [m["content"] for m in msgs] == ["open Zebra"]               # exactly what Claude gets today


async def test_plain_open_needs_an_exact_folder_name(monkeypatch):
    """'open Zoom' must not open DOMEvents(BikePicsZoom); 'open the zoom folder' may."""
    opened = []

    async def matches(name, kind=None, location=None):
        return [files.Candidate(Path("/x/BikePicsZoom"), 1, 5.0)]

    async def run(args, **kw):
        opened.append(args)
        return CmdResult(0, "", "")

    monkeypatch.setattr(files, "find_matches", matches)
    monkeypatch.setattr(files, "run", run)
    assert "error" in await files.find_and_open("zoom", "folder", exact=True) and not opened
    assert "opened" in await files.find_and_open("zoom", "folder") and opened


def test_exact_is_not_offered_to_the_brain():
    assert "exact" not in load_all_tools().get("find_and_open").parameters["properties"]


async def test_pending_yes_no_comes_first(cfg, tracker):
    w = World(cfg, tracker)
    w.agent.pending = PendingAction(call={"id": "1", "name": "send_text", "arguments": {}}, readback="Shall I?")
    await w.say("open Safari")
    assert w.said == ["Cancelled, sir."] and w.ran == []


async def test_stand_down_comes_first(cfg, tracker):
    w = World(cfg, tracker)
    res = await w.say("stand down")
    assert res.killed and w.ran == []


async def test_answer_to_a_question_goes_to_claude(cfg, tracker):
    w = World(cfg, tracker, turns=[text_turn("Right you are.")])
    w.agent.conversation.add_user("open my project")
    w.agent.conversation.add_assistant("Which one, sir?")
    await w.say("open Safari")
    assert w.ran == [] and len(w.cc.calls) == 1


async def test_follow_up_still_has_the_mac_tools(cfg, tracker):
    w = World(cfg, tracker, turns=[text_turn("Very good.")])
    await w.say("open Safari")
    await w.say("make it bigger")
    assert "open_app" in [t["function"]["name"] for t in w.cc.calls[0]["tools"]]
    roles = [m["role"] for m in w.cc.calls[0]["messages"]]
    assert roles == ["user", "assistant", "tool", "assistant", "user"]     # the opening shows as a real tool call


async def test_switched_off_goes_to_claude(cfg, tracker):
    w = World(cfg, tracker, turns=[text_turn("Sure?")])
    w.agent.cfg = dataclasses.replace(w.agent.cfg, local_commands=False)
    await w.say("open Safari")
    assert w.ran == [] and len(w.cc.calls) == 1


def test_only_harmless_tools_are_ever_used():
    texts = [*HANDLED, "launch Terminal", "pull up my budget", "open the zoom folder", "open Mail.app", "open up"]
    used = {name for t in texts for name, _ in (local_commands.parse(t) or local_commands.LocalCommand("")).tries}
    assert used == ALLOWED
