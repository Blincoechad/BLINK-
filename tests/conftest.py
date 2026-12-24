"""Shared test fixtures. Tests never touch the network, the mic, or real apps."""
from __future__ import annotations

import dataclasses
import json
import os

import httpx
import pytest

# Make sure a developer's real .env can't leak into tests.
for key in list(os.environ):
    if key.startswith(("GROQ_", "ANTHROPIC_", "BLINK_", "ELEVENLABS_", "DEEPGRAM_", "HA_", "GITHUB_")):
        os.environ.pop(key)

from blink.config import Settings  # noqa: E402
from blink.cost.tracker import CostTracker  # noqa: E402


@pytest.fixture
def cfg(tmp_path):
    s = Settings()
    return dataclasses.replace(s, data_dir=tmp_path, logs_dir=tmp_path, groq_api_key="test-key",
                               daily_budget_usd=0.0, brain="auto", follow_up_mode="questions",
                               local_commands=False, model_picker=False,   # older tests check the Claude route for these
                               vad_silence_ms=700)      # the default, whatever his .env says


@pytest.fixture
def tracker(cfg, tmp_path):
    return CostTracker(tmp_path / "test.db", cfg)


def sse(chunks: list[dict], done: bool = True) -> bytes:
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
    if done:
        body += "data: [DONE]\n\n"
    return body.encode()


def mock_transport(status: int = 200, body: bytes = b"", capture: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if capture is not None:
            capture.append(json.loads(request.content or b"{}"))
        return httpx.Response(status, content=body, headers={"content-type": "text/event-stream"})
    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def _private_actions_log(tmp_path, monkeypatch):
    """Tool executions in tests must not land in the real blink/logs/actions.log."""
    from blink.tools import registry as reg_mod
    monkeypatch.setattr(reg_mod, "ACTIONS_LOG", tmp_path / "actions.log")


@pytest.fixture(autouse=True)
def _never_touch_the_real_usage_db(monkeypatch, tmp_path):
    """Tests must not count toward BLINK's real daily limits (blink/data/blink.db)."""
    from blink.cost import tracker as tr
    monkeypatch.setattr(tr, "_tracker", tr.CostTracker(tmp_path / "global-usage.db"))


@pytest.fixture(autouse=True)
def _online(monkeypatch):
    """The offline check must not touch the network; tests that need "offline" replace this."""
    from blink import net

    async def online(timeout=1.0):
        return False
    monkeypatch.setattr(net, "is_offline", online)
