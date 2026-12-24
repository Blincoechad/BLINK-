"""
The voice loop.

    idle (wake word / ⌥ Space / orb click)
      -> listening (record until VAD_SILENCE_MS of silence; longer if the sentence sounds unfinished)
      -> thinking  (whisper.cpp -> agent -> brain, streaming)
      -> speaking  (sentence-by-sentence TTS, barge-in watched)
      -> idle      (or straight back to listening after a question / confirmation)

Without a microphone it still works: the HUD's text box and proactive alerts call
handle_text() / say_now(), and BLINK answers out loud.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

import numpy as np

from blink import trace
from blink.agent import CONFIRM_TTL, KILL_RE, Agent
from blink.audio.bargein import BargeInDetector, watch_for_barge_in
from blink.audio.clips import ClipSaver
from blink.audio.mic import MicStream
from blink.audio.stt import STT
from blink.audio.tts import Speaker, TTS
from blink.audio.vad import VAD, drain, record_utterance
from blink.audio.wakeword import PushToTalk, WhisperWakeWord, load_wake_word
from blink.config import Settings, settings as default_settings
from blink.events import bus
from blink.speech_text import SentenceSplitter, clean_for_speech
from blink.state import State, machine

log = logging.getLogger("blink.audio.pipeline")

# "Close all the windows except" / "Open Safari," / "leave the sticky abac-": he's still thinking.
UNFINISHED_RE = re.compile(r"(?:\b(?:and|or|but|except|the|a|an|my|to|with|for|then|because)[.\s]*|,|\.\.\.|…|\w[-–—])\s*$", re.I)
CONTINUE_SECONDS = 2.0      # how long to wait for the rest of an unfinished sentence
MAX_CONTINUES = 2


def sounds_unfinished(text: str) -> bool:
    return bool(UNFINISHED_RE.search(text)) and not KILL_RE.search(text)


class VoicePipeline:
    def __init__(self, agent: Agent, mic: bool = True, wake_word: bool = True, cfg: Settings | None = None) -> None:
        self.cfg = cfg or default_settings
        self.agent = agent
        self.want_mic = mic
        self.want_wake = wake_word
        self.mic = MicStream()
        self.vad = VAD(self.cfg.vad_aggressiveness)
        self.stt = STT(self.cfg)
        self.speaker = Speaker(TTS(self.cfg))
        self.wake = None
        self.ptt: PushToTalk | None = None
        self._trigger = asyncio.Event()
        self._busy = asyncio.Lock()
        self.mic_ok = False
        self.status: dict = {}
        self.clips = ClipSaver(self.cfg.voice_clips_dir)
        agent.on_kill = self._on_kill
        self._stand_down_task: asyncio.Task | None = None
        bus.on("control_job", self._on_control_job)

    # ------------------------------------------------------------------ screen-control jobs
    def _on_control_job(self, _event: str, data: dict) -> None:
        """While BLINK operates the Mac, the main loop is busy inside that turn: listen for "stand down" separately."""
        if data.get("active"):
            if self.mic_ok and (self._stand_down_task is None or self._stand_down_task.done()):
                try:
                    self._stand_down_task = asyncio.get_running_loop().create_task(self._keep_stand_down())
                except RuntimeError:
                    pass
        elif self._stand_down_task is not None:
            self._stand_down_task.cancel()
            self._stand_down_task = None

    STAND_DOWN_RESTARTS = 3

    async def _keep_stand_down(self, frames: asyncio.Queue | None = None) -> bool:
        """Run the listener for the whole job; if it crashes, log it and start it again (a few times)."""
        for attempt in range(self.STAND_DOWN_RESTARTS + 1):
            try:
                return await self._watch_stand_down(frames)
            except asyncio.CancelledError:
                return False
            except Exception as e:
                if attempt < self.STAND_DOWN_RESTARTS:
                    log.warning("the 'stand down' listener crashed during a screen job (%s): restarting it", e)
                    await asyncio.sleep(0.2)
        log.warning("the 'stand down' listener keeps crashing: saying 'stand down' won't stop this job; "
                    "moving the mouse, Esc or the orb's stop button still will")
        bus.emit("alert", {"level": "warn", "text": "Voice 'stand down' is off for this job: move the mouse to stop it."})
        return False

    async def _watch_stand_down(self, frames: asyncio.Queue | None = None) -> bool:
        """Short utterances only, own mic feed (barge-in keeps its own). True if it stopped the job."""
        from blink.control.session import stop_current
        q = frames if frames is not None else self.mic.subscribe()
        try:
            while True:
                audio = await record_utterance(q, self.vad, silence_ms=500, start_timeout=3600, max_seconds=5,
                                               noise_tolerance=self.cfg.vad_noise_tolerance)
                if audio is None or self._overlaps_own_voice(audio, silence_ms=500):
                    continue
                try:
                    text = await self.stt.transcribe(audio)
                except Exception:
                    continue
                if text and KILL_RE.search(text):
                    log.info("heard %r during a screen job: stopping it", text)
                    stop_current("you said stand down")
                    return True
        except asyncio.CancelledError:
            return False
        finally:
            if frames is None:
                self.mic.unsubscribe(q)

    # ------------------------------------------------------------------ control
    def trigger_listen(self) -> None:
        """Push-to-talk / orb click / 'ptt' from the UI."""
        self._trigger.set()

    def set_muted(self, muted: bool) -> None:
        self.mic.muted = muted
        machine.set_muted(muted)

    async def _on_kill(self) -> None:
        self.speaker.stop()

    async def say_now(self, text: str) -> None:
        """Speak something proactively (greeting, alerts, briefing)."""
        async with self._busy:
            splitter = SentenceSplitter()
            for sentence in splitter.feed(text) + splitter.flush():   # first words start sooner
                await self.speaker.speak(clean_for_speech(sentence))
            await self.speaker.wait_idle(timeout=120)
            machine.set(State.IDLE)

    async def handle_text(self, text: str) -> None:
        """Typed input from the HUD: same agent, spoken reply."""
        async with self._busy:
            trace.begin("hud_text")
            await self._converse(text, stt_ms=None)

    # ------------------------------------------------------------------ main loop
    async def run(self, stop: asyncio.Event) -> None:
        self.speaker.start()
        asyncio.create_task(self.speaker.tts.warm_up())
        loop = asyncio.get_running_loop()
        if self.want_mic:
            self.mic_ok = self.mic.start()
        if self.mic_ok and not self.stt.available():
            log.warning("STT unavailable: %s", self.stt.problem())
        if self.mic_ok:
            await self.stt.start()
            if self.want_wake:
                self.wake = await asyncio.to_thread(load_wake_word, self.cfg)
                if isinstance(self.wake, WhisperWakeWord) and not self.stt.whisper.available():
                    log.warning("wake word %r needs whisper.cpp (%s) — push-to-talk only",
                                self.wake.label, self.stt.whisper.problem())
                    self.wake = None
            self.ptt = PushToTalk(self.cfg.push_to_talk_hotkey, self.trigger_listen)
            if not self.ptt.start(loop):
                log.info("terminal push-to-talk unavailable: %s", self.ptt.error)
        self.status = {
            "mic": "on" if self.mic_ok else ("off" if not self.want_mic else f"error: {self.mic.error}"),
            "wake_word": self.wake.label if self.wake else "push-to-talk only",
            "stt": ("deepgram" if self.stt.deepgram.available() else f"whisper {self.cfg.whisper_model}")
                   if self.stt.available() else "unavailable",
            "tts": self.speaker.tts.active,
        }
        bus.emit("status", {"panel": "voice", **self.status})
        log.info("voice status: %s", self.status)
        if self.want_mic and not self.mic_ok:
            print(f"Microphone unavailable ({self.mic.error}). Use the HUD text box or --text mode.")

        if not self.mic_ok:
            await stop.wait()
            await self._shutdown()
            return

        frames = self.mic.subscribe()
        try:
            while not stop.is_set():
                trigger = await self._wait_for_trigger(frames, stop)
                if trigger is None:
                    continue
                kind, text, stt_ms = trigger
                async with self._busy:
                    if kind == "whisper":
                        # Whatever followed "Blink" is either the request itself, or still in the queue.
                        await self._listen_and_respond(frames, preroll=[], first_text=text or None,
                                                       first_stt_ms=stt_ms)
                    else:
                        await self._listen_and_respond(frames)
        finally:
            self.mic.unsubscribe(frames)
            await self._shutdown()

    async def _shutdown(self) -> None:
        self.mic.stop()
        if self.ptt:
            self.ptt.stop()
        await self.stt.stop()
        await self.speaker.close()

    async def _wait_for_trigger(self, frames: asyncio.Queue,
                                stop: asyncio.Event) -> tuple[str, str, float | None] | None:
        """
        Block until the wake word, the hotkey, or a UI trigger.
        Returns (kind, request_text, stt_ms): kind is "ptt", "wake" or "whisper"; request_text is
        what followed the wake word in the same breath (whisper engine only), else "".
        """
        self._trigger.clear()
        if self.wake:
            self.wake.reset()
        if isinstance(self.wake, WhisperWakeWord):
            return await self._wait_for_spoken_name(frames, stop)
        while not stop.is_set():
            if self._trigger.is_set():
                log.info("push-to-talk")
                trace.begin("voice")
                trace.mark("wake", kind="ptt")
                return ("ptt", "", None)
            try:
                frame = await asyncio.wait_for(frames.get(), timeout=0.25)
            except asyncio.TimeoutError:
                continue
            if self.mic.muted:
                continue
            if self.wake and self.wake.process(frame):
                log.info("wake word (%s)", self.wake.label)
                trace.begin("voice")
                trace.mark("wake", kind=self.wake.label)
                return ("wake", "", None)
        return None

    async def _wait_for_spoken_name(self, frames: asyncio.Queue,
                                    stop: asyncio.Event) -> tuple[str, str, float | None] | None:
        """Whisper wake word: transcribe each short burst of speech locally, fire if it starts with the name."""
        wake: WhisperWakeWord = self.wake
        while not stop.is_set():
            if self._trigger.is_set():
                log.info("push-to-talk")
                trace.begin("voice")
                trace.mark("wake", kind="ptt")
                return ("ptt", "", None)
            audio = await record_utterance(frames, self.vad, silence_ms=self.cfg.vad_silence_ms,
                                           start_timeout=0.5, max_seconds=wake.MAX_SECONDS,
                                           noise_tolerance=self.cfg.vad_noise_tolerance, pause_voice_ratio=self.cfg.vad_pause_voice_ratio)
            if self._trigger.is_set():
                log.info("push-to-talk")
                trace.begin("voice")
                trace.mark("wake", kind="ptt")
                return ("ptt", "", None)
            if audio is None or self.mic.muted:
                continue
            if self._overlaps_own_voice(audio):
                log.debug("ignored speech that overlapped BLINK's own voice")
                continue
            if len(audio) / 16000 >= wake.MAX_SECONDS - 0.1:
                continue        # long talk in the room, not a command
            t0 = time.time()
            try:
                text = await self.stt.whisper.transcribe(wake.pad(audio), prompt=wake.prompt, track=False)
            except Exception as e:
                log.warning("wake-word transcription failed: %s", e)
                await asyncio.sleep(1.0)
                continue
            stt_ms = (time.time() - t0) * 1000
            hit, request = wake.match(text)
            clip = self.clips.save(audio, "wake", raw=text, hit=hit)
            if not hit:
                log.debug("overheard (no wake word): %r", text)
                continue
            # Timings count from when he stopped talking: the recorder stops VAD_SILENCE_MS later.
            speech_end = t0 - self.cfg.vad_silence_ms / 1000
            t = trace.begin("voice")
            if t is not None:
                t.started = speech_end
            trace.mark("end_of_speech", at=speech_end)
            trace.mark("recorder_stop", at=t0, silence_ms=self.cfg.vad_silence_ms)
            trace.mark("wake", kind="whisper", raw=text, audio_s=round(len(audio) / 16000, 2),
                       stt_ms=round(stt_ms), request=request, clip=clip)
            log.info("wake word (%s)%s", wake.label, f" + request ({stt_ms:.0f} ms)" if request else "")
            return ("whisper", request, stt_ms)
        return None

    async def _listen_and_respond(self, frames: asyncio.Queue, preroll: list[np.ndarray] | None = None,
                                  first_text: str | None = None, first_stt_ms: float | None = None) -> None:
        follow_ups = 0
        relistened = False      # one more listen after noise while a yes/no is waiting
        while True:
            if self.mic.muted:
                return
            if first_text:
                # "Blink, what time is it?" — the request came with the wake word; no second listen.
                text, stt_ms, first_text = first_text, first_stt_ms, None
                trace.mark("transcript", text=text, with_wake=True)
                text, _ = await self._finish_sentence(frames, text, self.cfg.vad_silence_ms)
                machine.set(State.THINKING)
                log.info("heard: %s (with wake word)", text)
                interrupted = await self._converse(text, stt_ms, frames)
                if interrupted is not None:
                    preroll = interrupted
                    continue
                preroll = None      # drop our own reply from the queue before a follow-up listen
                if self._wants_follow_up(follow_ups):
                    follow_ups += 1
                    continue
                machine.set(State.IDLE)
                return
            machine.set(State.LISTENING)
            bus.emit("status", {"panel": "voice", "listening": True})
            if trace.current() is None:
                trace.begin("follow_up" if follow_ups else "barge_in" if preroll else "voice")
            if preroll is None:
                drain(frames)
            q, pipe_task = frames, None
            if preroll:
                q = asyncio.Queue()
                for f in preroll:
                    q.put_nowait(f)
                pipe_task = asyncio.create_task(_pipe(frames, q, 35.0))
            silence_ms = self._listen_silence_ms()
            try:
                audio = await record_utterance(q, self.vad, silence_ms=silence_ms,
                                               noise_tolerance=self.cfg.vad_noise_tolerance, pause_voice_ratio=self.cfg.vad_pause_voice_ratio,
                                               start_timeout=self.cfg.follow_up_seconds if follow_ups else 6.0)
            finally:
                if pipe_task:
                    pipe_task.cancel()
            preroll = None
            if audio is None:
                if not follow_ups:
                    log.info("listened but heard no speech")
                    trace.set(outcome="no_speech")
                    trace.end()
                else:
                    _drop_trace()       # a quiet follow-up window isn't a turn
                machine.set(State.IDLE)
                return
            stopped = time.time()
            trace.mark("end_of_speech", at=stopped - silence_ms / 1000)
            trace.mark("recorder_stop", at=stopped, silence_ms=silence_ms)
            trace.mark("audio", audio_s=round(len(audio) / 16000, 2), clip=self.clips.save(audio, "request"))
            machine.set(State.THINKING)
            t0 = time.time()
            try:
                text = await self.stt.transcribe(audio)
            except Exception as e:
                log.error("STT failed: %s", e)
                trace.set(outcome="stt_error", error=str(e))
                trace.end()
                machine.error("speech recognition failed")
                await self.speaker.speak("I didn't catch that, sir — my speech recognition is having a moment.")
                await self.speaker.wait_idle(30)
                machine.set(State.IDLE)
                return
            stt_ms = (time.time() - t0) * 1000
            trace.mark("transcript", text=text, stt_ms=round(stt_ms))
            if not text:
                log.info("speech recognised as blank/noise (%.1f s of audio)", len(audio) / 16000)
                trace.set(outcome="blank_transcript")
                trace.end()
                if self.agent.pending and not relistened:
                    relistened = True           # a door slamming is not his answer: listen once more
                    continue
                machine.set(State.IDLE)
                return
            relistened = False
            text, more_ms = await self._finish_sentence(frames, text, silence_ms)
            stt_ms = more_ms or stt_ms
            log.info("heard: %s (stt %.0f ms)", text, stt_ms)

            interrupted = await self._converse(text, stt_ms, frames)
            if interrupted is not None:
                preroll = interrupted           # Chad talked over BLINK: listen to him now
                follow_ups = 0
                continue
            # Keep listening without the wake word after a question or a read-back.
            if self._wants_follow_up(follow_ups):
                follow_ups += 1
                continue
            machine.set(State.IDLE)
            return

    def _listen_silence_ms(self) -> int:
        """How long a pause ends this listen: shorter while a yes/no is waiting."""
        pending = self.agent.pending
        if pending and time.time() - pending.created <= CONFIRM_TTL:
            return min(self.cfg.vad_confirm_silence_ms, self.cfg.vad_silence_ms)
        return self.cfg.vad_silence_ms

    async def _finish_sentence(self, frames: asyncio.Queue, text: str, silence_ms: int) -> tuple[str, float | None]:
        """
        "Close all the windows except" ... "Chrome": wait a little for the rest and join it, so BLINK never
        acts on half a sentence. A finished sentence or a stop phrase goes straight through.
        Returns (text, time the last part took to transcribe, or None if nothing was added).
        """
        stt_ms = None
        for _ in range(MAX_CONTINUES):
            if not sounds_unfinished(text):
                break
            machine.set(State.LISTENING)
            audio = await record_utterance(frames, self.vad, silence_ms=silence_ms, start_timeout=CONTINUE_SECONDS,
                                           noise_tolerance=self.cfg.vad_noise_tolerance,
                                           pause_voice_ratio=self.cfg.vad_pause_voice_ratio)
            if audio is None:
                break
            stopped = time.time()
            self.clips.save(audio, "request")
            machine.set(State.THINKING)
            try:
                more = await self.stt.transcribe(audio)
            except Exception as e:
                log.warning("couldn't transcribe the rest of the sentence: %s", e)
                break
            if not more:
                continue                        # a noise, not the rest of it
            stt_ms = (time.time() - stopped) * 1000
            trace.move("end_of_speech", at=stopped - silence_ms / 1000)
            # A stop phrase counts on its own: "text Mom and ... cancel" must cancel.
            text = more if KILL_RE.search(more) else re.sub(r"[.…\-–—\s]+$", "", text) + " " + more
            trace.mark("continued", text=text, stt_ms=round(stt_ms))
        machine.set(State.THINKING)
        return text, stt_ms

    def _overlaps_own_voice(self, audio: np.ndarray, silence_ms: int | None = None) -> bool:
        """
        Was BLINK talking at any point while this clip was recorded? Then the clip may be its own
        voice from the speakers (its greeting starts with "BLINK…"), so it must not wake it.
        The clip ended silence_ms ago (the pause it was recorded with, VAD_SILENCE_MS if not given) and
        lasted len(audio); 0.5 s margin for room echo.
        """
        if self.speaker.speaking:
            return True
        pause = self.cfg.vad_silence_ms if silence_ms is None else silence_ms
        window = len(audio) / 16000 + pause / 1000 + 0.5
        return time.monotonic() - self.speaker.last_audio_end < window

    def _wants_follow_up(self, follow_ups: int) -> bool:
        """After BLINK speaks, keep listening (no wake word) for his reply?"""
        mode = self.cfg.follow_up_mode
        if mode == "off" or self.cfg.follow_up_seconds <= 0 or self.agent.conversation_over:
            return False
        if self.agent.pending:                  # a read-back waiting for "yes" always gets a listen
            return follow_ups < max(3, self.cfg.follow_up_max)
        if mode == "always":
            return follow_ups < self.cfg.follow_up_max
        last = (self.agent.conversation.messages[-1:] or [{}])[0].get("content") or ""
        return last.strip().endswith("?") and follow_ups < 3

    async def _converse(self, text: str, stt_ms: float | None,
                        frames: asyncio.Queue | None = None) -> list[np.ndarray] | None:
        """Run one agent turn with streaming speech. Returns barge-in audio if interrupted."""
        self.speaker.first_audio_at = None
        started = time.time()
        barge_task = None
        barge_result: list[np.ndarray] | None = None

        async def speak(sentence: str) -> None:
            nonlocal barge_task
            await self.speaker.speak(sentence)
            if frames is not None and self.cfg.barge_in and barge_task is None:
                detector = BargeInDetector(self.vad, self.cfg.barge_in_echo_factor)
                barge_task = asyncio.create_task(watch_for_barge_in(
                    frames, detector, lambda: self.speaker.speaking, lambda: self.speaker.playback_level))
                barge_task.add_done_callback(_on_barge)

        def _on_barge(t: asyncio.Task) -> None:
            nonlocal barge_result
            if not t.cancelled() and t.result():
                barge_result = t.result()
                self.speaker.stop()
                self.agent.cancel()

        result = await self.agent.handle(text, speak, stt_ms=stt_ms, log_latency=False)
        await self.speaker.wait_idle(timeout=180)
        if barge_task and not barge_task.done():
            barge_task.cancel()
        first_audio_ms = (self.speaker.first_audio_at - started) * 1000 if self.speaker.first_audio_at else None
        if self.speaker.first_audio_at:
            trace.mark("first_audio", at=self.speaker.first_audio_at)
        trace.set(interrupted=barge_result is not None)
        trace.end()
        stt_part = stt_ms or 0
        log.info("latency: stt %.0f ms, first token %s ms, first audio %s ms (after end of speech: %s ms)",
                 stt_part, _fmt(result.first_token_ms), _fmt(first_audio_ms),
                 _fmt((first_audio_ms or 0) + stt_part if first_audio_ms else None))
        try:
            self.agent.tracker.log_latency(result.provider or "local", stt_ms, result.first_token_ms,
                                           (first_audio_ms + stt_part) if first_audio_ms else None,
                                           result.total_ms, text + " [voice]")
        except Exception:
            pass
        bus.emit("status", {"panel": "latency", "stt_ms": stt_ms, "first_audio_ms": first_audio_ms,
                            "provider": result.provider})
        if barge_result is None:
            machine.set(State.IDLE)
        return barge_result


async def _pipe(src: asyncio.Queue, dst: asyncio.Queue, seconds: float) -> None:
    """Copy live mic frames into a private queue for a while (used after barge-in)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            dst.put_nowait(await asyncio.wait_for(src.get(), 0.5))
        except (asyncio.TimeoutError, asyncio.QueueFull):
            continue


def _drop_trace() -> None:
    """A follow-up window that heard nothing isn't a turn: discard it without writing."""
    trace.reset()


def _fmt(v: float | None) -> str:
    return f"{v:.0f}" if v is not None else "-"
