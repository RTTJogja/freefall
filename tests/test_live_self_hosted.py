"""Local WebSocket exchanges with both custom Live protocols, without a GPU."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from websockets.asyncio.server import serve

from freefall.config import Config
from freefall.live import LIVE_PROMPT, TOOLS, LiveEvent, fallbacks, make_backend
from freefall.providers.base import ProviderError
from freefall.server.session import HEADER, Session
from freefall.types import Frame


@pytest.mark.parametrize("voice", [True, False])
def test_custom_realtime_exchange(monkeypatch, voice):
    vendor = "voicechat" if voice else "realtime-compatible"
    spec = vendor + ":model/one"
    monkeypatch.setenv("OPENAI_API_KEY", "do-not-forward")
    monkeypatch.delenv("VOICECHAT_API_KEY", raising=False)
    monkeypatch.setenv("REALTIME_COMPATIBLE_API_KEY", "custom-key")
    received = []

    async def host(ws):
        received.append((ws.request.path, ws.request.headers.get("Authorization")))
        for _ in range(2 if voice else 3):
            received.append(json.loads(await ws.recv()))
        call = dict(call_id="id1", name="find", arguments='{"target":"Back"}')
        event = (
            dict(type="response.function_call_arguments.done", **call)
            if voice
            else dict(type="response.output_item.done", item=dict(type="function_call", status="completed", **call))
        )
        await ws.send(json.dumps(event))
        await ws.send(json.dumps(dict(type="response.output_audio.delta", delta="AAE=")))
        async for item in ws:
            received.append(json.loads(item))

    async def run():
        async with serve(host, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            monkeypatch.setenv(f"FREEFALL_{vendor.upper().replace('-', '_')}_BASE_URL", f"http://127.0.0.1:{port}/v1")
            backend = make_backend(spec, Config(), speak=True)
            assert backend.name == spec
            assert fallbacks(spec) == ()
            await backend.connect(LIVE_PROMPT, TOOLS)
            try:
                await backend.send_audio(bytes(160), 24000)
                assert await backend.send_frame(Frame(b"x", 1, 1, t=0, seq=1)) == (not voice)
                events = backend.events()
                assert await anext(events) == LiveEvent(
                    "tool_call", call_id="id1", name="find", args={"target": "Back"}
                )
                await backend.send_tool_result("id1", "find", {"ok": True})
                assert await anext(events) == LiveEvent("audio_out", audio=b"\x00\x01")
            finally:
                await backend.close()

    asyncio.run(asyncio.wait_for(run(), timeout=5))
    assert received[0] == (("/v1/realtime", None) if voice else ("/v1/realtime?model=model%2Fone", "Bearer custom-key"))
    session = received[1]["session"]
    assert "transcription" not in session["audio"]["input"]
    assert {tool["name"] for tool in session["tools"]} == {tool.name for tool in TOOLS}
    assert received[2]["type"] == "input_audio_buffer.append"
    if not voice:
        assert received[3]["item"]["content"][0]["type"] == "input_image"
        assert received.pop()["type"] == "response.create"
    assert received[-1]["item"]["type"] == "function_call_output"


def test_requires_custom_host(monkeypatch):
    monkeypatch.delenv("FREEFALL_VOICECHAT_BASE_URL", raising=False)
    monkeypatch.delenv("FREEFALL_ALLOW_CLEARTEXT_BASE_URL", raising=False)
    with pytest.raises(ProviderError):
        make_backend("voicechat:test", Config())
    monkeypatch.setenv("FREEFALL_VOICECHAT_BASE_URL", "http://gpu.lan/v1")
    with pytest.raises(ValueError, match="cleartext"):
        make_backend("voicechat:test", Config())


def talk_session():
    s = Session(
        Config(
            provider="fake:scripted",
            decider="local",
            grounder="",
            stt="off",
            live_provider="realtime-compatible:gpu/voice",
        )
    )
    s.owner = True
    s.emit = AsyncMock()
    s.emit_media = AsyncMock()
    return s


async def release(s, pcm, **settings):
    s.media(HEADER.pack(2, 0, 1) + pcm)
    await s.receive(json.dumps({"type": "input.audio.end", "data": {"realtime": s.cfg.live_provider, **settings}}))
    if s.transcription:
        await s.transcription


@pytest.mark.parametrize("speak", [True, False])
def test_realtime_push_to_talk(monkeypatch, speak):
    received = []
    monkeypatch.setenv("OPENAI_API_KEY", "never-forward")
    monkeypatch.delenv("REALTIME_COMPATIBLE_API_KEY", raising=False)

    async def host(ws):
        received.append((ws.request.path, ws.request.headers.get("Authorization")))
        for _ in range(5):
            received.append(json.loads(await ws.recv()))
        done = json.dumps({"type": "response.done", "response": {"status": "completed"}})
        tool = dict(type="function_call", status="completed", name="say", arguments='{"text":"One"}', call_id="id1")
        await ws.send(json.dumps(dict(type="response.output_item.done", item=tool)))
        await ws.send(done)
        for _ in range(2):
            received.append(json.loads(await ws.recv()))
        await ws.send(json.dumps(dict(type="response.output_audio.delta", delta="AAE=")))
        await ws.send(json.dumps(dict(type="response.output_text.delta", delta="Done")))
        await ws.send(done)
        await ws.wait_closed()

    async def run():
        async with serve(host, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            monkeypatch.setenv("FREEFALL_REALTIME_COMPATIBLE_BASE_URL", f"http://127.0.0.1:{port}/v1")
            s = talk_session()
            s.ring.push(Frame(b"x", 1, 1, t=0))
            await release(s, b"\x10\x10" * 6000, speak=speak)
            assert s.live is None and not s.audio and s.status == "Listening"
            s.emit.assert_any_await("say", text="One")
            s.emit.assert_any_await("live.transcript", role="agent", text="Done", final=True)
            if speak:
                s.emit_media.assert_awaited_once_with(3, b"\x00\x01")
            else:
                s.emit_media.assert_not_awaited()
            await s.close()

    asyncio.run(asyncio.wait_for(run(), timeout=5))
    assert received[0] == ("/v1/realtime?model=gpu%2Fvoice", None)
    assert [e["type"] for e in received[1:]] == [
        "session.update",
        "conversation.item.create",
        "input_audio_buffer.append",
        "input_audio_buffer.commit",
        "response.create",
        "conversation.item.create",
        "response.create",
    ]
    session = received[1]["session"]
    assert session["audio"]["input"]["turn_detection"] is None
    assert session["output_modalities"] == (["audio"] if speak else ["text"])
    assert received[2]["item"]["content"][0]["type"] == "input_image"
    assert received[6]["item"]["type"] == "function_call_output"


def test_talk_rejects_unapproved_servers_local_speech_and_silence(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected Realtime connection")

    monkeypatch.setattr("freefall.live.make_backend", forbidden)

    async def run():
        for owner, stt, model in [
            (False, "off", "gpu/voice"),
            (True, "whisper-local", "gpu/voice"),
            (True, "off", "other"),
        ]:
            s = talk_session()
            s.owner = owner
            s.cfg.stt = stt
            await release(s, b"\x10\x10" * 6000, realtime="realtime-compatible:" + model)
            assert not s.audio and s.transcription is None
            s.emit.assert_awaited_once_with("error", code="audio", message="Check your Realtime voice settings.")
            await s.close()
        s = talk_session()
        await release(s, bytes(12000))
        s.emit.assert_awaited_once_with("error", code="audio", message="No speech heard")
        await s.close()

    asyncio.run(run())
