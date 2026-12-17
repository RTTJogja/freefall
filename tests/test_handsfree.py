"""Native duplex revision, cancellation and bounded System 1 routing."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from brain_host import as_brain_host
from test_live_self_hosted import talk_session

from freefall.live import LiveEvent, make_backend, systemone
from freefall.types import Frame

SEARCH = "Open a new tab and search for zebras on Wikipedia"
BUTTON = dict(role="AXButton", title="Releases", x=10, y=20, w=40, h=20, value="private value")


def setup_live(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    monkeypatch.setenv("FREEFALL_VOICECHAT_BASE_URL", "http://127.0.0.1:8080/v1")
    monkeypatch.setenv("FREEFALL_SYSTEMONE_BASE_URL", "https://router.example/v1")
    monkeypatch.setenv("FREEFALL_SYSTEMONE_MODEL", "laya:multilingual")
    monkeypatch.setenv("SYSTEMONE_API_KEY", "router-token")
    s = talk_session()
    s.local = False
    s.platform = "macos"
    s.mode = "background"
    s.modes.add(s.mode)
    s.state["frontmost_app"] = "Helium"
    s.ring.push(Frame(b"x", 128, 96, t=s.clock.now(), seq=1))
    s.request = AsyncMock(return_value={"ok": True})
    s.plan = AsyncMock()
    agent = s.live_agent(make_backend("voicechat:nemotron", s.cfg), True)
    return s, agent


async def send(agent, text, item="a", final=False):
    await agent._on_event(LiveEvent("transcript_in", text=text, item_id=item, final=final))


async def begin(agent, item="a"):
    await agent._on_event(LiveEvent("activity", active=True, item_id=item))


def test_streaming_search_revisions_and_replays(monkeypatch):
    async def run():
        s, a = setup_live(monkeypatch)
        try:
            await begin(a)
            await send(a, "Open a new tab")
            await asyncio.sleep(0.50)
            s.request.assert_not_awaited()
            await send(a, " and search for zebras on Wikipedia")
            await asyncio.wait_for(a.handsfree.pending, 1)
            await a.direct_turn
            assert s.request.await_count == 1
            await send(a, SEARCH, final=True)
            await begin(a)
            await send(a, SEARCH, final=True)
            await begin(a, "b")
            await send(a, SEARCH, final=True)
            await send(a, "Actually, search for lions", "b")
            await asyncio.wait_for(a.handsfree.pending, 1)
            await a.direct_turn
            await send(a, "Actually, search for lions", "b", True)
            assert [c.kwargs["cmds"][0]["line"] for c in s.request.await_args_list] == [
                f'open "https://en.wikipedia.org/wiki/Special:Search?search={q}"' for q in ("zebras", "lions")
            ]
            s.plan.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("interrupt", ["stop", "nack", "focus", "revision", "privacy"])
def test_stale_partial_never_acts(monkeypatch, interrupt):
    async def run():
        s, a = setup_live(monkeypatch)
        try:
            await begin(a)
            await send(a, SEARCH)
            if interrupt == "stop":
                await send(a, ", stop")
                assert a.heard_stop
            elif interrupt == "nack":
                s.live = a
                await s.receive(json.dumps({"type": "computer.input.nack", "data": {"scope": "user_input"}}))
                await send(a, SEARCH, final=True)
                s.live = None
            elif interrupt == "focus":
                s.state["frontmost_app"] = "Finder"
            elif interrupt == "privacy":
                s.frames_held = "private"
            else:
                await send(a, " only if I ask again")
            await asyncio.sleep(0.25)
            s.request.assert_not_awaited()
            s.plan.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())


def test_interrupt_during_execution(monkeypatch):
    async def run():
        s, a = setup_live(monkeypatch)
        started = asyncio.Event()

        async def block(*args, **kwargs):
            started.set()
            await asyncio.Future()

        s.request.side_effect = block
        try:
            await begin(a)
            await send(a, SEARCH, final=True)
            await asyncio.wait_for(started.wait(), 1)
            await begin(a, "b")
            await send(a, "Stop", "b")
            assert a.heard_stop and s.job.done() and s.stopped
            await send(a, SEARCH, "b", True)
            s.request.assert_awaited_once()
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("case", ["success", "moved", "uncertain", "bad", "duplicate", "offline"])
def test_router_checks_live_control(monkeypatch, case):
    async def run():
        s, a = setup_live(monkeypatch)

        def reply(request):
            assert request.url == "https://router.example/v1/systemone"
            assert request.headers["authorization"] == "Bearer router-token"
            assert b"private value" not in request.content
            assert json.loads(request.content)["questions"]["action"]["criteria"]["c0"] == "click AXButton: Releases"
            if case == "offline":
                raise httpx.ConnectError("offline")
            if case == "bad":
                return httpx.Response(200, json={})
            p = 0.6 if case == "uncertain" else 0.98
            return httpx.Response(
                200,
                json={
                    "answers": {"action": {"type": "choice", "choice": "c0", "probabilities": {"c0": p, "wait": 1 - p}}}
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            monkeypatch.setattr(systemone, "client", lambda _: client)
            rows = [BUTTON, BUTTON] if case == "duplicate" else [BUTTON]
            a.resolver.ax_query = AsyncMock(side_effect=[rows, [] if case == "moved" else rows, []])
            s.live_act = AsyncMock(return_value=["click (ok)"])
            s.start = AsyncMock()
            try:
                await begin(a)
                await send(a, "Click Releases")
                await a.handsfree.pending
                s.live_act.assert_not_awaited()
                await send(a, "Click Releases", final=True)
                await a.direct_turn
                if case == "success":
                    s.live_act.assert_awaited_once_with(["click 30 30"])
                    assert a.resolver.ax_query.await_count == 3
                    s.start.assert_not_awaited()
                elif case == "moved":
                    s.live_act.assert_not_awaited()
                    s.start.assert_not_awaited()
                    assert "Control moved" in str(s.emit.await_args_list)
                else:
                    s.live_act.assert_not_awaited()
                    s.start.assert_awaited_once()
            finally:
                await s.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "text", ["Don't click Releases", "Click Send", "Click Delete", "Click OK and type my name", "What if I click Pay?"]
)
def test_sensitive_or_compound_requests_skip_router(text):
    assert systemone.target_text(text) is None


def test_continuous_speech_executes_first_clause_then_only_remainder(monkeypatch):
    async def run():
        s, a = setup_live(monkeypatch)
        try:
            await begin(a)
            await send(a, "Scroll down and")
            await a.direct_turn
            await s.job
            s.request.assert_awaited_once()
            await send(a, "Scroll down and search for lions on Wikipedia", final=True)
            await a.direct_turn
            assert s.request.await_count == 2
            assert s.request.await_args.kwargs["cmds"][0]["line"].endswith('search=lions"')
            s.plan.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())


def test_early_focus_is_revalidated_and_deduplicated(monkeypatch):
    async def run():
        s, a = setup_live(monkeypatch)
        row = dict(BUTTON, role="AXSearchField", title="Search")
        a.resolver.ax_query = AsyncMock(return_value=[row])
        a.handsfree.router.choose = AsyncMock(return_value=next(systemone.controls([row])))
        s.live_act = AsyncMock(return_value=["click (ok)"])
        try:
            await begin(a)
            await send(a, "Focus Search")
            await a.handsfree.pending
            await a.direct_turn
            s.live_act.assert_awaited_once()
            await send(a, "Focus Search", final=True)
            s.live_act.assert_awaited_once()
            assert "Result not verified" in str(s.emit.await_args_list)
        finally:
            await s.close()

    asyncio.run(run())
