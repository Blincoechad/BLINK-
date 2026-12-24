"""Which size of model a turn needs: "quick" (Haiku) or "standard" (Sonnet). Unsure = standard."""
from __future__ import annotations

import re

QUICK_RE = re.compile(
    r"^\W*(?:good (?:morning|afternoon|evening|night)|how are you|tell me (?:a|another) (?:joke|fun fact)|"
    r"who (?:was|wrote|invented|painted|discovered)|what does .+ mean|define|how do you (?:spell|say|pronounce)|"
    r"when was|where is|how many .+ (?:are )?in an?)\b", re.I)
# About him, or pointing back at the conversation: that needs context and judgement.
PERSONAL_RE = re.compile(r"\b(?:i|i'm|me|my|mine|we|our|us|that|this|it|those|these|he|she|they|him|her|them)\b", re.I)
MAX_WORDS = 12


def pick_tier(text: str, route: str, extra_tools: bool, answering: bool = False) -> str:
    """extra_tools: the sentence matched a tool category. answering: BLINK's last line was a question."""
    if route != "fast" or extra_tools or answering or len(text.split()) > MAX_WORDS:
        return "standard"
    about = re.sub(r"^\W*tell me\b", "", text, flags=re.I)
    return "quick" if QUICK_RE.search(text) and not PERSONAL_RE.search(about) else "standard"
