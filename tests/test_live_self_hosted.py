"""Local WebSocket exchanges with both custom Live protocols, without a GPU."""

import asyncio
import json

import pytest
from websockets.asyncio.server import serve

from freefall.config import Config
from freefall.live import LIVE_PROMPT, TOOLS, LiveEvent, fallbacks, make_backend
from freefall.providers.base import ProviderError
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
