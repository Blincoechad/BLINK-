"""
BLINK configuration.

Every setting comes from `.env` (loaded with python-dotenv) with a safe default,
so BLINK runs even when `.env` doesn't exist yet. Import the ready-made object:

    from blink.config import settings
    settings.groq_api_key
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# Project root = the B_L_I_N_K folder (one level above this file's package).
ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = ROOT / "blink"

load_dotenv(ROOT / ".env", override=False)


# ---------------------------------------------------------------------------
# Small helpers to read typed values from the environment
# ---------------------------------------------------------------------------
def _str(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


def _int(name: str, default: int) -> int:
    try:
        return int(_str(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_str(name, str(default)))
    except ValueError:
        return default


def _path(name: str, default: str) -> Path:
    """Paths may be relative to the project root or start with ~."""
    p = Path(_str(name, default)).expanduser()
    return p if p.is_absolute() else ROOT / p


def _list(name: str) -> list[str]:
    return [x.strip() for x in _str(name).split(",") if x.strip()]


@dataclass
class Settings:
    # ---- who / where ----
    user_name: str = field(default_factory=lambda: _str("BLINK_USER_NAME", "Chad"))
    location: str = field(default_factory=lambda: _str("BLINK_LOCATION", "Lakeland, FL"))
    latitude: float = field(default_factory=lambda: _float("BLINK_LATITUDE", 28.0395))
    longitude: float = field(default_factory=lambda: _float("BLINK_LONGITUDE", -81.9498))
    timezone: str = field(default_factory=lambda: _str("BLINK_TIMEZONE", "America/New_York"))

    # ---- brain ----
    brain: str = field(default_factory=lambda: _str("BLINK_BRAIN", "auto").lower())
    groq_api_key: str = field(default_factory=lambda: _str("GROQ_API_KEY"))
    groq_model: str = field(default_factory=lambda: _str("GROQ_MODEL", "openai/gpt-oss-120b"))
    groq_fast_model: str = field(default_factory=lambda: _str("GROQ_FAST_MODEL", "openai/gpt-oss-20b"))
    groq_rpm_limit: int = field(default_factory=lambda: _int("GROQ_RPM_LIMIT", 30))
    groq_rpd_limit: int = field(default_factory=lambda: _int("GROQ_RPD_LIMIT", 1000))
    groq_tpm_limit: int = field(default_factory=lambda: _int("GROQ_TPM_LIMIT", 8000))
    groq_tpd_limit: int = field(default_factory=lambda: _int("GROQ_TPD_LIMIT", 100000))

    # "open Safari", "volume 40", "what time is it" done on the Mac without an AI call (blink/local_commands.py).
    local_commands: bool = field(default_factory=lambda: _str("LOCAL_COMMANDS", "on").lower() in ("1", "on", "true", "yes"))

    claude_code_path: str = field(default_factory=lambda: _str("CLAUDE_CODE_PATH", "claude"))
    claude_code_model: str = field(default_factory=lambda: _str("CLAUDE_CODE_MODEL", "sonnet"))
    claude_code_fast_model: str = field(default_factory=lambda: _str("CLAUDE_CODE_FAST_MODEL", "haiku"))
    # Small talk and simple facts go to CLAUDE_CODE_FAST_MODEL, everything else to CLAUDE_CODE_MODEL (blink/brain/model_picker.py).
    model_picker: bool = field(default_factory=lambda: _str("MODEL_PICKER", "off").lower() in ("1", "on", "true", "yes"))
    claude_code_daily_soft_limit: int = field(default_factory=lambda: _int("CLAUDE_CODE_DAILY_SOFT_LIMIT", 150))
    claude_code_timeout_s: int = field(default_factory=lambda: _int("CLAUDE_CODE_TIMEOUT_S", 120))
    # Give up on Claude Code (and fall back) if it hasn't started answering in this many seconds; 0 = off.
    # When no other brain could take over (private data), it gets 25 s instead.
    claude_code_first_token_timeout_s: float = field(default_factory=lambda: _float("CLAUDE_CODE_FIRST_TOKEN_TIMEOUT_S", 10))
    claude_code_dev_timeout_s: int = field(default_factory=lambda: _int("CLAUDE_CODE_DEV_TIMEOUT_S", 900))
    projects_dir: Path = field(default_factory=lambda: _path("BLINK_PROJECTS_DIR", "~/DesktopFolders/WebsiteBuild"))

    anthropic_api_key: str = field(default_factory=lambda: _str("ANTHROPIC_API_KEY"))
    anthropic_fast_model: str = field(default_factory=lambda: _str("BLINK_FAST_MODEL", "claude-haiku-5-5"))
    anthropic_smart_model: str = field(default_factory=lambda: _str("BLINK_SMART_MODEL", "claude-sonnet-5-5"))

    # ---- screen control ("open Calendar and switch to week view") ----
    screen_control: bool = field(default_factory=lambda: _str("SCREEN_CONTROL", "off").lower() in ("1", "on", "true", "yes"))
    # Apps BLINK may operate without asking first. Others need a spoken yes (good for one job).
    screen_control_apps: list[str] = field(default_factory=lambda: _list("SCREEN_CONTROL_APPS") or
                                           ["Calculator", "TextEdit", "Calendar", "Notes"])
    screen_control_max_actions: int = field(default_factory=lambda: _int("SCREEN_CONTROL_MAX_ACTIONS", 40))
    screen_control_max_seconds: int = field(default_factory=lambda: _int("SCREEN_CONTROL_MAX_SECONDS", 240))
    # Claude Code model that runs a job; empty = CLAUDE_CODE_MODEL.
    screen_control_model: str = field(default_factory=lambda: _str("SCREEN_CONTROL_MODEL"))

    # ---- screen vision ("on my screen ...") ----
    screen_vision: bool = field(default_factory=lambda: _str("SCREEN_VISION", "on").lower() in ("1", "on", "true", "yes"))
    # Claude Code model for screen questions; empty = CLAUDE_CODE_MODEL.
    screen_vision_model: str = field(default_factory=lambda: _str("SCREEN_VISION_MODEL"))
    # Each monitor's screenshot is shrunk to this many pixels on its long side (smaller = faster).
    screen_vision_max_px: int = field(default_factory=lambda: _int("SCREEN_VISION_MAX_PX", 1600))

    # ---- voice in ----
    # WAKE_ENGINE=whisper: local whisper listens for WAKE_PHRASE as the first word ("Blink, what time is it?").
    # WAKE_ENGINE=openwakeword: a trained .onnx model (OPENWAKEWORD_MODEL_PATH) or the 'hey jarvis' stand-in.
    wake_engine: str = field(default_factory=lambda: _str("WAKE_ENGINE", "whisper").lower())
    wake_phrase: str = field(default_factory=lambda: _str("WAKE_PHRASE", "blink").lower())
    wakeword_model_path: str = field(default_factory=lambda: _str("OPENWAKEWORD_MODEL_PATH"))
    wakeword_fallback_phrase: str = field(default_factory=lambda: _str("OPENWAKEWORD_FALLBACK_PHRASE", "hey_jarvis"))
    wakeword_threshold: float = field(default_factory=lambda: _float("WAKEWORD_THRESHOLD", 0.5))
    push_to_talk_hotkey: str = field(default_factory=lambda: _str("PUSH_TO_TALK_HOTKEY", "<alt>+<space>"))
    picovoice_access_key: str = field(default_factory=lambda: _str("PICOVOICE_ACCESS_KEY"))
    whisper_model: str = field(default_factory=lambda: _str("WHISPER_MODEL", "base.en"))
    whisper_cpp_path: str = field(default_factory=lambda: _str("WHISPER_CPP_PATH", "whisper-cli"))
    whisper_threads: int = field(default_factory=lambda: _int("WHISPER_THREADS", 6))
    vad_silence_ms: int = field(default_factory=lambda: _int("VAD_SILENCE_MS", 700))
    # The same pause while a yes/no is waiting: "yes" needs no thinking time. Never longer than VAD_SILENCE_MS.
    vad_confirm_silence_ms: int = field(default_factory=lambda: _int("VAD_CONFIRM_SILENCE_MS", 1000))
    vad_aggressiveness: int = field(default_factory=lambda: _int("VAD_AGGRESSIVENESS", 2))
    # Share of "speech" frames still counted as silence at the end of an utterance (room noise). 0 = off.
    vad_noise_tolerance: float = field(default_factory=lambda: _float("VAD_NOISE_TOLERANCE", 0.1))
    # In the pause after he speaks, ignore sound quieter than this fraction of his voice. 0 = off.
    vad_pause_voice_ratio: float = field(default_factory=lambda: _float("VAD_PAUSE_VOICE_RATIO", 0.4))
    barge_in: bool = field(default_factory=lambda: _str("BARGE_IN", "on").lower() in ("1", "on", "true", "yes"))
    barge_in_echo_factor: float = field(default_factory=lambda: _float("BARGE_IN_ECHO_FACTOR", 2.5))
    # After BLINK finishes speaking, listen this long for him to start replying (no wake word needed).
    follow_up_seconds: float = field(default_factory=lambda: _float("FOLLOW_UP_SECONDS", 2.0))
    # always = after every reply; questions = only when BLINK asked something or awaits a yes; off = never.
    follow_up_mode: str = field(default_factory=lambda: _str("FOLLOW_UP_MODE", "always").lower())
    # Back-and-forth replies without the wake word before BLINK goes back to waiting for "Blink".
    follow_up_max: int = field(default_factory=lambda: _int("FOLLOW_UP_MAX", 6))
    deepgram_api_key: str = field(default_factory=lambda: _str("DEEPGRAM_API_KEY"))
    # Where scripts/voice_check.py collects your clips. Saved only while that script is running.
    voice_clips_dir: Path = field(default_factory=lambda: _path("VOICE_CLIPS_DIR", "tests/voice_clips"))

    # ---- voice out ----
    tts_engine: str = field(default_factory=lambda: _str("TTS_ENGINE", "piper").lower())
    piper_voice: str = field(default_factory=lambda: _str("PIPER_VOICE", "en_GB-alan-medium"))
    mac_say_voice: str = field(default_factory=lambda: _str("MAC_SAY_VOICE", "Daniel"))
    tts_rate: float = field(default_factory=lambda: _float("TTS_RATE", 1.0))
    elevenlabs_api_key: str = field(default_factory=lambda: _str("ELEVENLABS_API_KEY"))
    elevenlabs_voice_id: str = field(default_factory=lambda: _str("ELEVENLABS_VOICE_ID"))

    # ---- integrations ----
    github_token: str = field(default_factory=lambda: _str("GITHUB_TOKEN"))
    github_user: str = field(default_factory=lambda: _str("GITHUB_USER", "Blincoechad"))
    google_credentials_path: Path = field(default_factory=lambda: _path("GOOGLE_CREDENTIALS_PATH", "blink/secrets/credentials.json"))
    google_token_path: Path = field(default_factory=lambda: _path("GOOGLE_TOKEN_PATH", "blink/secrets/google_token.json"))
    google_gmail: bool = field(default_factory=lambda: _str("GOOGLE_GMAIL", "off").lower() in ("1", "on", "true", "yes"))
    # Which calendar events are his work shifts: by calendar name, by words in the title, or both.
    work_calendars: list[str] = field(default_factory=lambda: _list("BLINK_WORK_CALENDARS"))
    work_titles: list[str] = field(default_factory=lambda: _list("BLINK_WORK_TITLES"))
    ha_url: str = field(default_factory=lambda: _str("HA_URL").rstrip("/"))
    ha_token: str = field(default_factory=lambda: _str("HA_TOKEN"))
    jobfisher_api_url: str = field(default_factory=lambda: _str("JOBFISHER_API_URL").rstrip("/"))
    budget_api_url: str = field(default_factory=lambda: _str("BUDGET_API_URL").rstrip("/"))
    tavily_api_key: str = field(default_factory=lambda: _str("TAVILY_API_KEY"))
    brave_api_key: str = field(default_factory=lambda: _str("BRAVE_API_KEY"))

    # ---- behaviour ----
    daily_budget_usd: float = field(default_factory=lambda: _float("BLINK_DAILY_BUDGET_USD", 0.0))
    quiet_hours: str = field(default_factory=lambda: _str("BLINK_QUIET_HOURS", "23:00-07:00"))
    briefing_time: str = field(default_factory=lambda: _str("BLINK_BRIEFING_TIME", "08:00"))
    briefing_days: str = field(default_factory=lambda: _str("BLINK_BRIEFING_DAYS", "mon-fri"))
    conversation_idle_min: int = field(default_factory=lambda: _int("BLINK_CONVERSATION_IDLE_MIN", 10))
    ws_port: int = field(default_factory=lambda: _int("BLINK_WS_PORT", 47823))
    important_senders: list[str] = field(default_factory=lambda: _list("BLINK_IMPORTANT_SENDERS"))
    # Per-turn stage timings in blink/logs/turns.jsonl (TURN_TRACE=0 turns it off).
    turn_trace: bool = field(default_factory=lambda: _str("TURN_TRACE", "1").lower() in ("1", "on", "true", "yes"))

    # ---- paths ----
    root: Path = ROOT
    persona_path: Path = PACKAGE_DIR / "persona.md"
    data_dir: Path = PACKAGE_DIR / "data"
    logs_dir: Path = PACKAGE_DIR / "logs"
    secrets_dir: Path = PACKAGE_DIR / "secrets"
    models_dir: Path = ROOT / "models"

    def __post_init__(self) -> None:
        for d in (self.data_dir, self.logs_dir, self.secrets_dir, self.models_dir):
            d.mkdir(parents=True, exist_ok=True)

    # ---- convenience checks ----
    @property
    def paid_allowed(self) -> bool:
        """Paid providers are only ever used when the daily budget is above zero."""
        return self.daily_budget_usd > 0

    @property
    def has_groq(self) -> bool:
        return bool(self.groq_api_key)

    @property
    def has_claude_code(self) -> bool:
        return shutil.which(self.claude_code_path) is not None or Path(self.claude_code_path).expanduser().exists()

    @property
    def has_anthropic(self) -> bool:
        return bool(self.anthropic_api_key) and self.paid_allowed

    @property
    def has_google(self) -> bool:
        return self.google_token_path.exists()

    @property
    def has_home_assistant(self) -> bool:
        return bool(self.ha_url and self.ha_token)

    def missing_report(self) -> list[str]:
        """Human-readable list of optional features that are switched off."""
        missing = []
        if not self.has_groq:
            missing.append("Groq key (fast chat) — using Claude Code for everything")
        if not self.has_claude_code:
            missing.append("Claude Code CLI not found — heavy tasks unavailable")
        if not self.has_google:
            missing.append("Google sign-in — Calendar is off")
        if not self.github_token:
            missing.append("GitHub token — GitHub tools are off")
        if not self.has_home_assistant:
            missing.append("Home Assistant — smart home is off")
        if self.wake_engine == "openwakeword" and not self.wakeword_model_path:
            missing.append(f"custom 'Hey Blink' model — using '{self.wakeword_fallback_phrase}' stand-in")
        return missing


settings = Settings()


def reload_settings() -> Settings:
    """Re-read .env (used by tests and the settings panel)."""
    global settings
    load_dotenv(ROOT / ".env", override=True)
    settings = Settings()
    return settings
