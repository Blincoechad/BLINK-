"""
Wake word — 100% local. Audio never leaves the Mac until the wake word fires.

Engine (WAKE_ENGINE):
  - whisper (default): say "Blink" as the first word; checked by the local whisper.cpp server.
  - openwakeword: free, open source, always-on tiny model.
  - Custom "Hey Blink" model: set OPENWAKEWORD_MODEL_PATH to your trained .onnx (see README).
  - Until then: the built-in "hey jarvis" model stands in (OPENWAKEWORD_FALLBACK_PHRASE).
Optional: Porcupine (Picovoice) if PICOVOICE_ACCESS_KEY is set and `pvporcupine` is installed.
Always available: push-to-talk (⌥ Space) — see PushToTalk below and the Electron global shortcut.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import Callable

import numpy as np

from blink.config import Settings, settings as default_settings

log = logging.getLogger("blink.audio.wakeword")

OWW_CHUNK = 1280   # 80 ms at 16 kHz — what openWakeWord expects


class OpenWakeWord:
    name = "openwakeword"

    def __init__(self, cfg: Settings | None = None) -> None:
        self.cfg = cfg or default_settings
        self.model = None
        self.label = ""
        self.error = ""
        self._buf = np.zeros(0, dtype=np.int16)
        self._cooldown = 0

    def load(self) -> bool:
        try:
            from openwakeword.model import Model
        except ImportError as e:
            self.error = f"openwakeword not installed ({e})"
            return False
        custom = self.cfg.wakeword_model_path
        try:
            if custom and Path(custom).expanduser().exists():
                path = str(Path(custom).expanduser())
                self.model = Model(wakeword_models=[path], inference_framework="onnx")
                self.label = "hey blink"
            else:
                phrase = self.cfg.wakeword_fallback_phrase
                try:
                    from openwakeword.utils import download_models
                    download_models([phrase])
                except Exception as e:  # already downloaded, or offline
                    log.debug("openwakeword download_models: %s", e)
                self.model = Model(wakeword_models=[phrase], inference_framework="onnx")
                self.label = phrase.replace("_", " ")
        except Exception as e:
            self.error = f"openWakeWord failed to load: {e}"
            log.warning(self.error)
            return False
        log.info("wake word ready: %r", self.label)
        return True

    def process(self, frame: np.ndarray) -> bool:
        """Feed 30 ms frames; returns True once when the wake word is heard."""
        if self.model is None:
            return False
        self._buf = np.concatenate([self._buf, frame])
        fired = False
        while len(self._buf) >= OWW_CHUNK:
            chunk, self._buf = self._buf[:OWW_CHUNK], self._buf[OWW_CHUNK:]
            scores = self.model.predict(chunk)
            if self._cooldown > 0:
                self._cooldown -= 1
                continue
            if scores and max(scores.values()) >= self.cfg.wakeword_threshold:
                fired = True
                self._cooldown = 15          # ~1.2 s so one "hey blink" doesn't fire twice
                self.model.reset()
        return fired

    def reset(self) -> None:
        self._buf = np.zeros(0, dtype=np.int16)
        if self.model is not None:
            self.model.reset()


class WhisperWakeWord:
    """
    Wake word = the first word of what you say, checked by the local whisper.cpp server
    (never Deepgram: audio doesn't leave the Mac before the wake word).

        "Blink."                    -> listen for the request
        "Blink, what time is it?"   -> answer straight away (one breath, no pause needed)
        "Hey Blink, ..." / "OK Blink, ..." also work.
        "Don't blink" / "a blank page" / "link the file" do not: the name must come first.

    The pipeline segments speech with the VAD and calls `match()` on each transcript.
    """
    name = "whisper"
    # Whisper hears a lone "Blink" as "link"/"bling" without context; this hint fixes that
    # without making it hear "Blink" in "Link the file..." (tested on 7 voices, Dec 2026).
    PROMPT_TEMPLATE = "Talking to my assistant, {name}."
    LEADERS = {"hey", "hi", "ok", "okay", "yo", "oh", "so"}
    MAX_SECONDS = 15.0          # longer speech is conversation in the room, not a command

    def __init__(self, cfg: Settings | None = None) -> None:
        self.cfg = cfg or default_settings
        self.phrase = (self.cfg.wake_phrase or "blink").strip().lower()
        self.label = self.phrase
        self.prompt = self.PROMPT_TEMPLATE.format(name=self.phrase.title())
        self.error = ""
        words = self.phrase.split()
        self._words = words
        # Common whisper spellings of the single word "blink".
        self._variants = {words[-1], words[-1] + "s", words[-1] + "'s", "bling"} if words == ["blink"] else {words[-1]}

    def load(self) -> bool:
        return True

    @staticmethod
    def pad(audio: np.ndarray, seconds: float = 0.5) -> np.ndarray:
        """Silence around the clip: whisper drops a leading "Blink" less often (46/49 -> 48/49 in tests)."""
        z = np.zeros(int(16000 * seconds), dtype=np.int16)
        return np.concatenate([z, audio.astype(np.int16), z])

    @staticmethod
    def _tokens(text: str) -> list[str]:
        out = []
        for raw in text.lower().split():
            w = "".join(ch for ch in raw if ch.isalnum() or ch == "'")
            if w:
                out.append(w)
        return out

    def match(self, text: str) -> tuple[bool, str]:
        """(heard the wake word?, the rest of the sentence as the request — may be empty)."""
        raw_words = text.strip().split()
        toks = self._tokens(text)
        if not toks:
            return False, ""
        n = len(self._words)

        def at(i: int) -> bool:
            cand = toks[i:i + n]
            return len(cand) == n and cand[:-1] == self._words[:-1] and cand[-1] in self._variants

        # The name first, or after up to two fillers ("hey", "ok", ...).
        i = 0
        while not at(i):
            if i >= 2 or i >= len(toks) - 1 or toks[i] not in self.LEADERS:
                return False, ""
            i += 1
        # Map back to the original words to keep capitalisation/punctuation of the request.
        consumed, j = 0, 0
        while j < len(raw_words) and consumed < i + n:
            if self._tokens(raw_words[j]):
                consumed += 1
            j += 1
        rest = " ".join(raw_words[j:]).lstrip(" ,.!?-").strip()
        return True, (rest[:1].upper() + rest[1:]) if rest else ""

    def reset(self) -> None:
        pass


class PorcupineWakeWord:
    """Optional alternative (needs a free Picovoice account key)."""
    name = "porcupine"

    def __init__(self, cfg: Settings | None = None) -> None:
        self.cfg = cfg or default_settings
        self.handle = None
        self.label = "jarvis"
        self.error = ""
        self._buf = np.zeros(0, dtype=np.int16)

    def load(self) -> bool:
        if not self.cfg.picovoice_access_key:
            self.error = "no PICOVOICE_ACCESS_KEY"
            return False
        try:
            import pvporcupine
            custom = self.cfg.wakeword_model_path
            if custom.endswith(".ppn") and Path(custom).exists():
                self.handle = pvporcupine.create(access_key=self.cfg.picovoice_access_key, keyword_paths=[custom])
                self.label = "hey blink"
            else:
                self.handle = pvporcupine.create(access_key=self.cfg.picovoice_access_key, keywords=["jarvis"])
            return True
        except Exception as e:
            self.error = f"Porcupine unavailable: {e}"
            return False

    def process(self, frame: np.ndarray) -> bool:
        self._buf = np.concatenate([self._buf, frame])
        n = self.handle.frame_length
        fired = False
        while len(self._buf) >= n:
            chunk, self._buf = self._buf[:n], self._buf[n:]
            if self.handle.process(chunk) >= 0:
                fired = True
        return fired

    def reset(self) -> None:
        self._buf = np.zeros(0, dtype=np.int16)


def load_wake_word(cfg: Settings | None = None):
    """Best available wake-word engine, or None (→ push-to-talk only)."""
    cfg = cfg or default_settings
    if cfg.wake_engine == "whisper":
        ww = WhisperWakeWord(cfg)
        log.info("wake word ready: %r (whisper)", ww.label)
        return ww
    if cfg.picovoice_access_key:
        pv = PorcupineWakeWord(cfg)
        if pv.load():
            return pv
    oww = OpenWakeWord(cfg)
    if oww.load():
        return oww
    log.warning("no wake word engine: %s — push-to-talk only", oww.error)
    return None


class PushToTalk:
    """
    Global hotkey (default ⌥ Space) via pynput. Needs Accessibility / Input Monitoring
    permission for the terminal running BLINK. When the Electron UI is running, it
    registers the same shortcut itself and sends `ptt` over the WebSocket instead.
    """

    def __init__(self, hotkey: str, on_press: Callable[[], None]) -> None:
        self.hotkey = hotkey
        self.on_press = on_press
        self._listener = None
        self.error = ""

    def start(self, loop: asyncio.AbstractEventLoop) -> bool:
        try:
            from pynput import keyboard
        except Exception as e:
            self.error = f"pynput unavailable: {e}"
            return False

        def fire():
            loop.call_soon_threadsafe(self.on_press)

        try:
            self._listener = keyboard.GlobalHotKeys({self.hotkey: fire})
            self._listener.daemon = True
            self._listener.start()
        except Exception as e:
            self.error = f"hotkey failed: {e}"
            return False
        return True

    def stop(self) -> None:
        if self._listener:
            self._listener.stop()


def run_in_thread(fn: Callable, *args) -> threading.Thread:
    t = threading.Thread(target=fn, args=args, daemon=True)
    t.start()
    return t
