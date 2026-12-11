"""Cost math, budget gate and free-tier quota tracking."""
import time

from blink.cost.tracker import estimate_cost


def test_free_providers_cost_nothing():
    assert estimate_cost("groq", "llama-3.3-70b-versatile", 10_000, 5_000) == 0.0
    assert estimate_cost("claude_code", "sonnet", 10_000, 5_000) == 0.0
    assert estimate_cost("piper", chars=5000) == 0.0


def test_paid_estimates():
    # sonnet: $3/M in, $15/M out
    assert round(estimate_cost("anthropic_api", "claude-sonnet-5-5", 1_000_000, 0), 4) == 3.0
    assert round(estimate_cost("anthropic_api", "claude-haiku-5-5", 0, 1_000_000), 4) == 5.0
    assert round(estimate_cost("deepgram", seconds=60), 4) == 0.0043
    assert round(estimate_cost("elevenlabs", chars=1000), 4) == 0.30


def test_log_and_spent_today(tracker):
    tracker.log("groq", "m", "llm", 100, 20)
    tracker.log("anthropic_api", "claude-sonnet-5-5", "llm", 1_000_000, 0)
    assert tracker.spent_today() == 3.0
    assert tracker.spent_by_provider_today()["groq"] == 0.0


def test_budget_zero_blocks_paid(tracker):
    assert tracker.cfg.daily_budget_usd == 0.0
    assert tracker.can_spend(0.0001) is False


def test_budget_positive_allows_until_cap(tracker):
    tracker.cfg.daily_budget_usd = 1.0
    assert tracker.can_spend(0.5)
    tracker.log("anthropic_api", "sonnet", "llm", 300_000, 0)  # $0.90
    assert not tracker.can_spend(0.2)


def test_groq_quota_levels(tracker):
    tracker.cfg.groq_rpd_limit = 10
    tracker.cfg.groq_rpm_limit = 100
    old = time.time() - 3600
    for _ in range(7):
        tracker.log("groq", "m", "llm", 1, 1, ts=old)
    assert tracker.quota("groq")["level"] == "ok"
    tracker.log("groq", "m", "llm", 1, 1, ts=old)
    assert tracker.quota("groq")["level"] == "warn"          # 80%
    tracker.log("groq", "m", "llm", 1, 1, ts=old)
    tracker.log("groq", "m", "llm", 1, 1, ts=old)
    assert tracker.quota("groq")["level"] == "exhausted"     # 100%


def test_fast_model_tracked_separately(tracker):
    tracker.cfg.groq_rpd_limit = 2
    for _ in range(5):
        tracker.log("groq_fast", "llama-3.1-8b-instant", "llm", 1, 1)
    assert tracker.quota("groq")["dims"]["requests_per_day"]["used"] == 0


def test_spoken_summary_free(tracker):
    tracker.log("groq", "m", "llm", 1, 1)
    s = tracker.spoken_summary()
    assert "Groq: 1 of" in s and "nothing" in s


def test_latency_logging(tracker):
    tracker.log_latency("groq", 300, 800, 1200, 2000, "hello")
    assert tracker.recent_latency()[0]["first_audio_ms"] == 1200
