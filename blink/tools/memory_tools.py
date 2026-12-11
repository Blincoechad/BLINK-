"""remember / recall / forget — long-term memory tools (private: never sent to Groq)."""
from __future__ import annotations

import asyncio

from blink.memory.long_term import get_long_term
from blink.tools.registry import tool


@tool("remember", "Save a lasting fact about Chad or his world when he asks you to remember something "
                  "(write it as a full sentence, e.g. 'Chad's mom's birthday is March 3').",
      {"fact": {"type": "string"}, "subject": {"type": "string", "description": "who/what it's about; default Chad"}},
      required=["fact"], category="memory", private=True)
async def remember(fact: str, subject: str = "Chad"):
    r = await asyncio.to_thread(get_long_term().remember, fact, subject, "chad")
    if "error" not in r:
        r["spoken"] = "Noted, sir." if "remembered" in r else "Updated, sir."
    return r


@tool("recall", "Search long-term memory for facts related to a question.", {"query": {"type": "string"}},
      required=["query"], category="memory", private=True)
async def recall(query: str):
    return {"memories": await asyncio.to_thread(get_long_term().recall, query, 5)}


@tool("forget", "Delete a remembered fact (the closest match to the description).", {"fact": {"type": "string"}},
      required=["fact"], category="memory", private=True)
async def forget(fact: str):
    r = await asyncio.to_thread(get_long_term().forget, fact)
    if "forgot" in r:
        r["spoken"] = "Forgotten, sir."
    return r
