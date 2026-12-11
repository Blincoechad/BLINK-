"""
Turning streamed LLM tokens into speakable sentences.

SentenceSplitter.feed(delta) returns any complete sentences so far; flush() returns
the rest. Sentences go to TTS one at a time while the LLM keeps generating — that's
what keeps BLINK's first words under ~2-3 seconds.
"""
from __future__ import annotations

import re

ABBREVIATIONS = {"mr", "mrs", "ms", "dr", "st", "vs", "etc", "e.g", "i.e", "approx", "no", "fig", "jr", "sr", "a.m", "p.m"}

_END = re.compile(r"([.!?…]+)([\"')\]]*)(\s+|$)")


def clean_for_speech(text: str) -> str:
    """Remove markdown and symbols that sound silly when read aloud."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)          # [label](url) -> label
    text = re.sub(r"https?://[^\s,;)]+", "the link", text)
    text = re.sub(r"[*_#>]+", "", text)
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.M)
    text = text.replace("°F", " degrees").replace("°", " degrees").replace("&", " and ")
    return re.sub(r"\s+", " ", text).strip()


class SentenceSplitter:
    def __init__(self, min_chars: int = 12, soft_max: int = 220) -> None:
        self.buf = ""
        self.min_chars = min_chars
        self.soft_max = soft_max

    def feed(self, delta: str) -> list[str]:
        self.buf += delta
        out: list[str] = []
        while True:
            cut = self._find_cut()
            if cut is None:
                break
            sentence, self.buf = self.buf[:cut].strip(), self.buf[cut:].lstrip()
            if sentence:
                out.append(sentence)
        return out

    def flush(self) -> list[str]:
        rest, self.buf = self.buf.strip(), ""
        return [rest] if rest else []

    def _find_cut(self) -> int | None:
        for m in _END.finditer(self.buf):
            end = m.end()
            if m.group(3) == "" :
                return None  # punctuation at the very end: wait to see what follows (could be "3.5")
            before = self.buf[:m.start()]
            word = re.split(r"\s", before)[-1].lower().rstrip(".") if before else ""
            if m.group(1) == "." and word in ABBREVIATIONS:
                continue
            if len(self.buf[:end].strip()) < self.min_chars:
                continue
            return end
        if "\n" in self.buf:
            i = self.buf.index("\n")
            if self.buf[:i].strip():
                return i + 1
            self.buf = self.buf[i + 1:]
            return None
        if len(self.buf) > self.soft_max:
            # Very long sentence: break at the last comma/semicolon to keep audio flowing.
            i = max(self.buf.rfind(", ", 0, self.soft_max), self.buf.rfind("; ", 0, self.soft_max))
            if i > self.min_chars:
                return i + 2
        return None
