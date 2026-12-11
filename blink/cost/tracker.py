"""
Cost & quota tracker.

Every LLM / STT / TTS call is logged to SQLite with provider, model, tokens or
characters, and an estimated cost (always $0.00 for free providers). The tracker
also knows each free tier's limits, so the brain router can warn at 80% and switch
providers at 100% instead of failing.

    tracker.log("groq", "llama-3.3-70b-versatile", "llm", input_tokens=900, output_tokens=40)
    tracker.quota("groq")   -> {"level": "ok" | "warn" | "exhausted", "pct": 0.12, ...}
    tracker.spent_today()   -> 0.0
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from blink.config import Settings, settings as default_settings

# Paid prices in USD (estimates — check the provider pages for current pricing).
# LLMs: per million tokens (input, output). STT: per audio minute. TTS: per 1,000 characters.
PRICES = {
    "anthropic_api": {
        "haiku": (1.00, 5.00),
        "sonnet": (3.00, 15.00),
        "opus": (5.00, 25.00),
    },
    "deepgram": {"per_minute": 0.0043},
    "elevenlabs": {"per_1k_chars": 0.30},
    "tavily": {"per_request": 0.008},
    "brave": {"per_request": 0.005},
}

FREE_PROVIDERS = {"groq", "groq_fast", "claude_code", "whisper_cpp", "piper", "say", "openwakeword", "duckduckgo", "open_meteo"}

WARN_AT = 0.80


def estimate_cost(provider: str, model: str = "", input_tokens: int = 0, output_tokens: int = 0,
                  chars: int = 0, seconds: float = 0.0, requests: int = 0) -> float:
    """Return the estimated USD cost of one call. Free providers always cost 0."""
    if provider in FREE_PROVIDERS:
        return 0.0
    table = PRICES.get(provider)
    if not table:
        return 0.0
    if provider == "anthropic_api":
        family = next((k for k in table if k in model.lower()), "sonnet")
        p_in, p_out = table[family]
        return input_tokens / 1_000_000 * p_in + output_tokens / 1_000_000 * p_out
    if provider == "deepgram":
        return seconds / 60 * table["per_minute"]
    if provider == "elevenlabs":
        return chars / 1000 * table["per_1k_chars"]
    if "per_request" in table:
        return max(requests, 1) * table["per_request"]
    return 0.0


class CostTracker:
    def __init__(self, db_path: Path | str | None = None, cfg: Settings | None = None) -> None:
        self.cfg = cfg or default_settings
        self.db_path = str(db_path or (self.cfg.data_dir / "blink.db"))
        self.tz = ZoneInfo(self.cfg.timezone)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL") if self.db_path != ":memory:" else None
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                provider TEXT NOT NULL,
                model TEXT,
                kind TEXT,                -- llm | stt | tts | search
                input_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,
                chars INTEGER DEFAULT 0,
                seconds REAL DEFAULT 0,
                cost_usd REAL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts);
            CREATE TABLE IF NOT EXISTS latency (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                provider TEXT,
                stt_ms REAL, first_token_ms REAL, first_audio_ms REAL, total_ms REAL,
                user_text TEXT
            );
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
            """
        )
        self._conn.commit()

    # ------------------------------------------------------------------ logging
    def log(self, provider: str, model: str = "", kind: str = "llm", input_tokens: int = 0,
            output_tokens: int = 0, chars: int = 0, seconds: float = 0.0, cost: float | None = None,
            ts: float | None = None) -> float:
        if cost is None:
            cost = estimate_cost(provider, model, input_tokens, output_tokens, chars, seconds)
        with self._lock:
            self._conn.execute(
                "INSERT INTO usage (ts, provider, model, kind, input_tokens, output_tokens, chars, seconds, cost_usd)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (ts or time.time(), provider, model, kind, int(input_tokens), int(output_tokens), int(chars),
                 float(seconds), float(cost)),
            )
            self._conn.commit()
        return cost

    def log_latency(self, provider: str, stt_ms: float | None, first_token_ms: float | None,
                    first_audio_ms: float | None, total_ms: float | None, user_text: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO latency (ts, provider, stt_ms, first_token_ms, first_audio_ms, total_ms, user_text)"
                " VALUES (?,?,?,?,?,?,?)",
                (time.time(), provider, stt_ms, first_token_ms, first_audio_ms, total_ms, user_text[:200]),
            )
            self._conn.commit()

    def set_meta(self, key: str, value) -> None:
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, json.dumps(value)))
            self._conn.commit()

    def get_meta(self, key: str, default=None):
        row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    # ------------------------------------------------------------------ queries
    def _day_start(self, now: float | None = None) -> float:
        dt = datetime.fromtimestamp(now or time.time(), self.tz)
        return dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    def _sum(self, sql: str, params: tuple) -> tuple:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def spent_today(self, now: float | None = None) -> float:
        (total,) = self._sum("SELECT COALESCE(SUM(cost_usd),0) FROM usage WHERE ts >= ?", (self._day_start(now),))
        return round(total, 6)

    def spent_by_provider_today(self, now: float | None = None) -> dict[str, float]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT provider, SUM(cost_usd) FROM usage WHERE ts >= ? GROUP BY provider", (self._day_start(now),)
            ).fetchall()
        return {p: round(c, 6) for p, c in rows}

    def spent_month(self, now: float | None = None) -> float:
        dt = datetime.fromtimestamp(now or time.time(), self.tz).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        (total,) = self._sum("SELECT COALESCE(SUM(cost_usd),0) FROM usage WHERE ts >= ?", (dt.timestamp(),))
        return round(total, 6)

    def requests(self, provider: str, since: float, kind: str = "llm") -> int:
        (n,) = self._sum("SELECT COUNT(*) FROM usage WHERE provider=? AND kind=? AND ts >= ?", (provider, kind, since))
        return n

    def tokens(self, provider: str, since: float) -> int:
        (n,) = self._sum(
            "SELECT COALESCE(SUM(input_tokens + output_tokens),0) FROM usage WHERE provider=? AND ts >= ?",
            (provider, since),
        )
        return n

    # ------------------------------------------------------------------ budget
    def can_spend(self, estimated_usd: float = 0.0, now: float | None = None) -> bool:
        """Paid calls are allowed only when the daily budget is > 0 and wouldn't be exceeded."""
        budget = self.cfg.daily_budget_usd
        if budget <= 0:
            return False
        return self.spent_today(now) + estimated_usd <= budget

    # ------------------------------------------------------------------ quotas
    def limits(self, provider: str) -> dict[str, int]:
        if provider == "groq":
            return {
                "requests_per_minute": self.cfg.groq_rpm_limit,
                "requests_per_day": self.cfg.groq_rpd_limit,
                "tokens_per_minute": self.cfg.groq_tpm_limit,
                "tokens_per_day": self.cfg.groq_tpd_limit,
            }
        if provider == "claude_code":
            return {"requests_per_day": self.cfg.claude_code_daily_soft_limit}
        return {}

    def quota(self, provider: str, now: float | None = None) -> dict:
        """Usage vs. free-tier limits. level = ok | warn (≥80%) | exhausted (≥100%)."""
        now = now or time.time()
        day, minute = self._day_start(now), now - 60
        used = {
            "requests_per_minute": self.requests(provider, minute),
            "requests_per_day": self.requests(provider, day),
            "tokens_per_minute": self.tokens(provider, minute),
            "tokens_per_day": self.tokens(provider, day),
        }
        limits = self.limits(provider)
        dims = {k: {"used": used[k], "limit": v, "pct": (used[k] / v if v else 0.0)} for k, v in limits.items()}
        worst = max((d["pct"] for d in dims.values()), default=0.0)
        # Day-level exhaustion is what matters for switching; per-minute just means "wait a moment".
        day_pct = max((d["pct"] for k, d in dims.items() if k.endswith("per_day")), default=0.0)
        minute_pct = max((d["pct"] for k, d in dims.items() if k.endswith("per_minute")), default=0.0)
        level = "ok"
        if worst >= WARN_AT:
            level = "warn"
        if day_pct >= 1.0 or minute_pct >= 1.0:
            level = "exhausted"
        result = {"provider": provider, "level": level, "pct": round(worst, 3), "day_pct": round(day_pct, 3),
                  "minute_pct": round(minute_pct, 3), "dims": dims}
        if provider == "claude_code":
            result["subscription"] = self.get_meta("claude_code_rate_limit", {})
        return result

    def summary(self, now: float | None = None) -> dict:
        """Everything the HUD and the 'how much quota' command need."""
        return {
            "spent_today": self.spent_today(now),
            "spent_month": self.spent_month(now),
            "budget": self.cfg.daily_budget_usd,
            "by_provider": self.spent_by_provider_today(now),
            "groq": self.quota("groq", now),
            "claude_code": self.quota("claude_code", now),
        }

    def spoken_summary(self, now: float | None = None) -> str:
        s = self.summary(now)
        g, c = s["groq"], s["claude_code"]
        gd = g["dims"].get("requests_per_day", {"used": 0, "limit": 0})
        cd = c["dims"].get("requests_per_day", {"used": 0, "limit": 0})
        parts = [
            f"Groq: {gd['used']} of {gd['limit']} requests today.",
            f"Claude Code: {cd['used']} of my {cd['limit']} daily calls.",
        ]
        sub = c.get("subscription") or {}
        if sub.get("five_hour") is not None:
            parts.append(f"Your Claude subscription is at {round(sub['five_hour'] * 100)} percent of its five-hour window.")
        spent = s["spent_today"]
        parts.append("Spend today: nothing, sir — all free." if spent == 0 else f"Spend today: {spent:.2f} dollars.")
        return " ".join(parts)

    def recent_latency(self, n: int = 20) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, provider, stt_ms, first_token_ms, first_audio_ms, total_ms FROM latency ORDER BY id DESC LIMIT ?",
                (n,),
            ).fetchall()
        keys = ("ts", "provider", "stt_ms", "first_token_ms", "first_audio_ms", "total_ms")
        return [dict(zip(keys, r)) for r in rows]


_tracker: CostTracker | None = None


def get_tracker() -> CostTracker:
    global _tracker
    if _tracker is None:
        _tracker = CostTracker()
    return _tracker
