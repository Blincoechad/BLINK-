"""No network: say so quickly, never blame a slow one, and keep the local commands working."""
import dataclasses
import errno
import socket
import stat
import time

import pytest

from blink import net
from blink.brain import claude_code
from blink.brain.base import Offline, ProviderError
from blink.brain.claude_code import ClaudeCodeProvider
from blink.brain.router import BrainRouter
from blink.net import is_offline            # the real one; conftest replaces net.is_offline for everything else
from tests.fakes import ScriptedProvider, text_turn
from tests.test_agent import Spoken, make_agent, reg  # noqa: F401  (fixture)

HI = [{"role": "user", "content": "hi"}]


def _claude(tmp_path, body):
    script = tmp_path / "claude"
    script.write_text("#!/bin/sh\ncat > /dev/null\n" + body)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


def _go_offline(monkeypatch, answers=(True,)):
    asked = []

    async def fake(timeout=1.0):
        asked.append(1)
        return answers[min(len(asked), len(answers)) - 1]
    monkeypatch.setattr(net, "is_offline", fake)
    return asked


async def _collect(gen):
    return [ev async for ev in gen]


def _router(cfg, tracker, cc, groq=None):
    return BrainRouter(dataclasses.replace(cfg, brain="claude_first"), tracker,
                       providers={"claude_code": cc, "groq": groq or ScriptedProvider("groq", [])})


async def test_offline_is_said_within_two_seconds(cfg, tracker, reg, tmp_path, monkeypatch):  # noqa: F811
    _go_offline(monkeypatch)
    c = dataclasses.replace(cfg, claude_code_path=_claude(tmp_path, "exec sleep 10\n"))
    groq = ScriptedProvider("groq", [])
    agent, _, _ = make_agent(c, tracker, reg, [])
    agent.router = _router(c, tracker, ClaudeCodeProvider(c, tracker), groq)
    out, t0 = Spoken(), time.time()
    await agent.handle("tell me about Florida", out)
    assert time.time() - t0 < 2.2 and out == ["We're offline, sir."]        # and no "switching to Groq"
    assert groq.calls == [] and agent.router._cooling == {}                 # back online: Claude is first again


async def test_wifi_reconnecting_does_not_give_up(cfg, tracker, tmp_path, monkeypatch):
    asked = _go_offline(monkeypatch, (True, False))
    line = '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"Hello."}}}'
    c = dataclasses.replace(cfg, claude_code_path=_claude(tmp_path, f"sleep 1.4\necho '{line}'\n"))
    evs = await _collect(ClaudeCodeProvider(c, tracker).stream("s", HI))
    assert len(asked) == 2 and evs[0].text == "Hello."


async def test_a_prompt_answer_never_checks_the_network(cfg, tracker, tmp_path, monkeypatch):
    asked = _go_offline(monkeypatch)
    monkeypatch.setattr(claude_code, "OFFLINE_CHECK_AFTER_S", 2)        # room for a slow start on a busy Mac
    line = '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"Hello."}}}'
    c = dataclasses.replace(cfg, claude_code_path=_claude(tmp_path, f"echo '{line}'\nsleep 3\n"))
    evs = await _collect(ClaudeCodeProvider(c, tracker).stream("s", HI))
    assert evs[0].text == "Hello." and asked == []


async def test_groq_network_error_while_offline(cfg, tracker, monkeypatch):
    _go_offline(monkeypatch)
    groq = ScriptedProvider("groq", [ProviderError("Groq network error")])
    r = BrainRouter(cfg, tracker, providers={"groq": groq, "claude_code": ScriptedProvider("claude_code", [])})
    with pytest.raises(Offline):
        await _collect(r.stream("s", HI))


async def test_failure_while_online_still_falls_back(cfg, tracker):
    cc = ScriptedProvider("claude_code", [ProviderError("boom")])
    evs = await _collect(_router(cfg, tracker, cc, ScriptedProvider("groq", [text_turn("Hello.")])).stream("s", HI))
    assert any(e.type == "notice" for e in evs) and any("Hello" in e.text for e in evs)


async def test_private_requests_get_longer_because_nobody_can_take_over(cfg, tracker, tmp_path, monkeypatch):
    monkeypatch.setattr(claude_code, "PATIENT_FIRST_TOKEN_S", 5)
    line = '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"Two emails."}}}'
    c = dataclasses.replace(cfg, claude_code_path=_claude(tmp_path, f"sleep 1\necho '{line}'\n"),
                            claude_code_first_token_timeout_s=0.4)
    groq = ScriptedProvider("groq", [text_turn("Groq here.")])
    r = _router(c, tracker, ClaudeCodeProvider(c, tracker), groq)
    evs = await _collect(r.stream("s", HI, route="private"))
    assert evs[0].text == "Two emails." and groq.calls == []
    evs = await _collect(r.stream("s", HI, route="fast"))                   # here Groq takes over at once
    assert evs[0].type == "notice" and len(groq.calls) == 1


async def test_local_commands_work_offline(cfg, tracker, monkeypatch):
    from tests.test_local_commands import World
    _go_offline(monkeypatch)
    w = World(cfg, tracker)
    await w.say("open Safari")
    assert w.ran == [("open_app", "Safari")] and w.cc.calls == []


# ---------------------------------------------------------------- the check itself (no real network)
def _loop(monkeypatch, lookup, connect=None):
    import asyncio

    async def getaddrinfo(host, port, **kw):
        if isinstance(lookup, Exception):
            raise lookup
        if lookup == "hang":
            await asyncio.sleep(30)
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.1", 443))]

    async def sock_connect(sock, addr):
        if connect:
            raise connect
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo, raising=False)
    monkeypatch.setattr(loop, "sock_connect", sock_connect, raising=False)
    for k in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(k, raising=False)


async def test_check_certain_offline(monkeypatch):
    _loop(monkeypatch, socket.gaierror(8, "nodename nor servname provided"))
    assert await is_offline()
    _loop(monkeypatch, None, OSError(errno.ENETUNREACH, "Network is unreachable"))
    assert await is_offline()


async def test_check_unsure_counts_as_online(monkeypatch):
    _loop(monkeypatch, None)
    assert not await is_offline()
    _loop(monkeypatch, None, ConnectionRefusedError(errno.ECONNREFUSED, "refused"))
    assert not await is_offline()
    _loop(monkeypatch, "hang")
    assert not await is_offline(timeout=0.1)
    _loop(monkeypatch, socket.gaierror(8, "x"))
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy")
    assert not await is_offline()
