"""Small talk on the quick model, everything else on the standard one."""
import dataclasses
import json

import pytest

from blink import trace
from blink.agent import CORE_CATEGORIES, select_categories
from blink.brain.base import BrainEvent
from blink.brain.model_picker import pick_tier
from blink.brain.router import classify
from tests.fakes import text_turn, tool_turn
from tests.test_agent import Spoken, make_agent, reg  # noqa: F401  (fixture)


@pytest.mark.parametrize("text, tier", [
    ("Good morning", "quick"), ("who wrote Dracula?", "quick"), ("tell me a joke", "quick"),
    ("hey, click the first result", "standard"), ("who is my manager", "standard"),
    ("when is my next class", "standard"), ("who is the president", "standard"), ("check my email", "standard"),
    ("yes", "standard"),
])
def test_pick_tier(text, tier):
    assert pick_tier(text, classify(text), bool(select_categories(text) - CORE_CATEGORIES)) == tier


def test_an_answer_to_blinks_question_is_standard():
    assert pick_tier("Good morning", "fast", False, answering=True) == "standard"


def _agent(cfg, tracker, reg, turns, on=True):  # noqa: F811
    return make_agent(dataclasses.replace(cfg, model_picker=on), tracker, reg, turns)[:2]


async def test_quick_only_for_the_first_round(cfg, tracker, reg):  # noqa: F811
    agent, groq = _agent(cfg, tracker, reg, [tool_turn("get_time", {}), text_turn("Good morning, sir.")])
    await agent.handle("Good morning", Spoken())
    assert [c["fast"] for c in groq.calls] == [True, False]


async def test_off_means_always_standard(cfg, tracker, reg):  # noqa: F811
    agent, groq = _agent(cfg, tracker, reg, [text_turn("Good morning, sir.")], on=False)
    await agent.handle("Good morning", Spoken())
    assert [c["fast"] for c in groq.calls] == [False]


async def test_reply_to_a_question_uses_the_standard_model(cfg, tracker, reg):  # noqa: F811
    agent, groq = _agent(cfg, tracker, reg, [text_turn("Which greeting would you like, sir?"), text_turn("Right.")])
    await agent.handle("hello there", Spoken())
    await agent.handle("Good morning", Spoken())
    assert [c["fast"] for c in groq.calls] == [False, False]


async def test_tier_and_model_are_logged(cfg, tracker, reg, tmp_path):  # noqa: F811
    trace.configure(tmp_path / "t.jsonl", enabled=True)
    trace.reset()
    try:
        turn = [BrainEvent("text", text="Morning, sir."), BrainEvent("done", model="claude-haiku-x")]
        agent, _ = _agent(cfg, tracker, reg, [turn])
        await agent.handle("Good morning", Spoken())
        row = json.loads((tmp_path / "t.jsonl").read_text())
        assert row["tier"] == "quick" and row["model"] == "claude-haiku-x"
    finally:
        trace.configure(None, enabled=True)
        trace.reset()
