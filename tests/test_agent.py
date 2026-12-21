"""The agent turn loop: persona/context injection, tools, confirmation flow, kill switch."""
import dataclasses

import httpx
import pytest

from blink.agent import Agent, select_categories
from blink.brain.router import BrainRouter
from blink.context import SituationalContext
from blink.events import EventBus
from blink.state import StateMachine
from blink.tools.registry import ToolRegistry, tool
from tests.fakes import ScriptedProvider, text_turn, tool_turn


@pytest.fixture
def reg():
    r = ToolRegistry()
    executed = []

    @tool("get_time", "time", category="core", reg=r)
    async def get_time():
        executed.append("get_time")
        return {"time": "3:00 PM"}

    @tool("send_text", "text someone", {"to": {"type": "string"}, "message": {"type": "string"}},
          required=["to", "message"], risk="confirm", category="phone", reg=r,
          readback=lambda a: f"Texting {a['to']}: '{a['message']}'. Shall I send it, sir?")
    async def send_text(to, message):
        executed.append(("send_text", to, message))
        return {"sent": True, "spoken": "Sent, sir."}

    @tool("read_email", "read email", category="google", private=True, reg=r)
    async def read_email():
        return {"body": "the secret plans"}

    r.executed = executed
    return r


def make_agent(cfg, tracker, reg, groq_turns, cc_turns=None):
    groq = ScriptedProvider("groq", groq_turns)
    cc = ScriptedProvider("claude_code", cc_turns or [])
    router = BrainRouter(cfg, tracker, providers={"groq": groq, "claude_code": cc})
    ctx = SituationalContext(cfg, transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    agent = Agent(router=router, tools=reg, context=ctx, cfg=cfg, tracker=tracker, bus=EventBus(),
                  state=StateMachine(EventBus()))
    return agent, groq, cc


class Spoken(list):
    async def __call__(self, s):
        self.append(s)


async def test_persona_and_context_injected(cfg, tracker, reg):
    agent, groq, _ = make_agent(cfg, tracker, reg, [text_turn("Good afternoon, sir.")])
    out = Spoken()
    res = await agent.handle("hello", out)
    system = groq.calls[0]["system"]
    assert "You are **BLINK**" in system and "Chad" in system
    assert "# Current situation" in system and "Lakeland, FL" in system
    assert res.reply == "Good afternoon, sir." and res.provider == "groq"


async def test_safe_tool_runs_then_answers(cfg, tracker, reg):
    agent, groq, _ = make_agent(cfg, tracker, reg, [tool_turn("get_time", {}), text_turn("It's three, sir.")])
    out = Spoken()
    await agent.handle("what time is it", out)
    assert reg.executed == ["get_time"]
    assert groq.calls[1]["messages"][-1]["role"] == "tool"
    assert out[-1] == "It's three, sir."


async def test_confirm_tool_reads_back_and_waits_for_yes(cfg, tracker, reg):
    agent, _, cc = make_agent(cfg, tracker, reg, [], [tool_turn("send_text", {"to": "Mom", "message": "On my way."})])
    out = Spoken()
    res = await agent.handle("text Mom on my way", out)
    assert res.awaiting_confirmation
    assert "Texting Mom: 'On my way.'" in out[-1]
    assert reg.executed == []                       # nothing sent yet
    res2 = await agent.handle("yes, send it", out)
    assert reg.executed == [("send_text", "Mom", "On my way.")]
    assert out[-1] == "Sent, sir."


async def test_anything_but_yes_cancels(cfg, tracker, reg):
    agent, _, _ = make_agent(cfg, tracker, reg, [], [tool_turn("send_text", {"to": "Mom", "message": "hi"})])
    out = Spoken()
    await agent.handle("text mom hi", out)
    await agent.handle("actually, no wait", out)
    assert reg.executed == [] and out[-1] == "Cancelled, sir."
    assert agent.pending is None


async def test_yes_with_negation_cancels(cfg, tracker, reg):
    agent, _, _ = make_agent(cfg, tracker, reg, [], [tool_turn("send_text", {"to": "Mom", "message": "hi"})])
    out = Spoken()
    await agent.handle("text mom hi", out)
    await agent.handle("yes, no, don't", out)
    assert reg.executed == []


async def test_kill_switch(cfg, tracker, reg):
    agent, _, _ = make_agent(cfg, tracker, reg, [], [tool_turn("send_text", {"to": "Mom", "message": "hi"})])
    killed = []

    async def on_kill():
        killed.append(True)
    agent.on_kill = on_kill
    out = Spoken()
    await agent.handle("text mom hi", out)
    res = await agent.handle("Blink, stand down", out)
    assert res.killed and killed and agent.pending is None and out[-1] == "Standing down."


async def test_cancel_inside_sentence_is_not_kill(cfg, tracker, reg):
    agent, _, _ = make_agent(cfg, tracker, reg, [text_turn("Which meeting, sir?")])
    res = await agent.handle("cancel my three o'clock meeting", Spoken())
    assert not res.killed


async def test_private_tool_result_reroutes_away_from_groq(cfg, tracker, reg):
    agent, groq, cc = make_agent(cfg, tracker, reg, [tool_turn("read_email", {})], [text_turn("It's about plans.")])
    await agent.handle("hey what's new", Spoken())
    assert len(groq.calls) == 1 and len(cc.calls) == 1       # follow-up went to Claude Code
    assert "the secret plans" in str(cc.calls[0]["messages"])


async def test_private_request_says_one_moment(cfg, tracker, reg):
    agent, groq, cc = make_agent(cfg, tracker, reg, [], [text_turn("You have two unread.")])
    out = Spoken()
    await agent.handle("check my email", out)
    assert out[0] == "One moment, sir." and not groq.calls


async def test_local_intent_needs_no_llm(cfg, tracker, reg):
    agent, groq, _ = make_agent(cfg, tracker, reg, [])

    async def quota(_):
        return "Plenty left."
    agent.add_intent(r"quota", quota)
    out = Spoken()
    await agent.handle("how much quota do I have left", out)
    assert out == ["Plenty left."] and not groq.calls


def test_tool_category_selection():
    assert "phone" in select_categories("text mom")
    assert "google" in select_categories("what's on my calendar tomorrow")
    assert "google" in select_categories("and after that?", previous={"google"})
    assert "phone" not in select_categories("what's the weather")


# ----------------------------------------------------------------------------- "open X" must call a tool
@pytest.fixture
def reg_open(reg):
    @tool("find_and_open", "find a file or folder by name and open it", {"name": {"type": "string"}},
          required=["name"], category="mac", reg=reg)
    async def find_and_open(name):
        reg.executed.append(("find_and_open", name))
        return {"opened": f"/Users/chad/DesktopFolders/{name}"}
    return reg


async def test_open_request_calls_find_and_open(cfg, tracker, reg_open):
    agent, groq, _ = make_agent(cfg, tracker, reg_open, [
        tool_turn("find_and_open", {"name": "WebsiteBuild"}), text_turn("WebsiteBuild is open, sir.")])
    out = Spoken()
    await agent.handle("open WebsiteBuild", out)
    assert reg_open.executed == [("find_and_open", "WebsiteBuild")]
    assert "find_and_open" in [t["function"]["name"] for t in groq.calls[0]["tools"]]
    assert out == ["WebsiteBuild is open, sir."]


async def test_claiming_without_a_tool_call_is_caught(cfg, tracker, reg_open):
    """The brain says 'Opening…' but calls nothing: that line is never spoken, it's told to call the tool."""
    agent, groq, _ = make_agent(cfg, tracker, reg_open, [
        text_turn("Opening your B_L_I_N_K folder now, sir."),
        tool_turn("find_and_open", {"name": "B_L_I_N_K"}),
        text_turn("Your project folder is open, sir.")])
    out = Spoken()
    res = await agent.handle("open my B_L_I_N_K folder", out)
    assert reg_open.executed == [("find_and_open", "B_L_I_N_K")]
    assert not any("Opening your" in s for s in out)
    assert out[-1] == "Your project folder is open, sir." and res.tools_used == ["find_and_open"]
    assert "did not call any tool" in groq.calls[1]["messages"][-1]["content"]


async def test_repeated_false_claim_is_admitted_not_spoken(cfg, tracker, reg_open):
    agent, _, _ = make_agent(cfg, tracker, reg_open, [
        text_turn("Opening it, sir."), text_turn("Done, sir.")])
    out = Spoken()
    await agent.handle("open WebsiteBuild", out)
    assert reg_open.executed == []
    assert out == ["I'm afraid I didn't manage to actually do that, sir. Could you say it again?"]


async def test_clarifying_question_and_plain_answers_pass(cfg, tracker, reg_open):
    agent, groq, _ = make_agent(cfg, tracker, reg_open, [
        text_turn("Which one, sir: the project or the archive?"),
        text_turn("Open source means the code is public.")])
    out = Spoken()
    await agent.handle("open WebsiteBuild", out)
    assert out == ["Which one, sir: the project or the archive?"]
    out2 = Spoken()
    await agent.handle("what does open source mean", out2)
    assert out2 == ["Open source means the code is public."] and len(groq.calls) == 2   # no nudge round


@pytest.mark.parametrize("text", ["thanks", "Thank you, Blink.", "that's all", "no thanks", "nope", "I'm good",
                                  "Okay, thanks, that's all.", "bye", "no, that's it"])
async def test_dismissal_ends_conversation(cfg, tracker, reg, text):
    agent, groq, _ = make_agent(cfg, tracker, reg, [])
    out = Spoken()
    await agent.handle(text, out)
    assert agent.conversation_over and out == ["Very good, sir."] and not groq.calls


@pytest.mark.parametrize("text", ["thanks for opening Safari, now open Mail", "no I meant the other file",
                                  "what's the weather"])
async def test_real_requests_are_not_dismissals(cfg, tracker, reg, text):
    agent, groq, _ = make_agent(cfg, tracker, reg, [text_turn("Right away, sir.")])
    await agent.handle(text, Spoken())
    assert not agent.conversation_over and groq.calls
