"""Local WebSocket exchanges with both custom Live protocols, without a GPU."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from websockets.asyncio.server import serve

from freefall.config import Config
from freefall.live import LIVE_PROMPT, TOOLS, LiveEvent, fallbacks, make_backend
from freefall.live.agent import computer_request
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


@pytest.mark.parametrize(
    "command",
    ["Please click Releases", "Okay, so can you open a new tab and search for Zebra on Wikipedia and summarize it"],
)
def test_native_live_screen_and_action(monkeypatch, command):
    """A saved OpenAI URL points to native VoiceChat and a separate vision model."""
    from http import HTTPStatus

    import httpx

    from freefall.providers import _http

    requests = []
    frames = []
    heard = asyncio.Event()
    acted = asyncio.Event()
    question = "Can you tell me what's opening in my screen here?"
    refusal = "I cannot open new tabs or search the internet."

    def process_request(conn, req):
        requests.append((req.path, req.headers.get("Authorization")))
        if req.path == "/v1/realtime/health":
            return conn.respond(
                HTTPStatus.OK,
                json.dumps({"service": "nemotron-voicechat-websocket-server", "mode": "native", "status": "ok"}),
            )
        return None

    async def host(ws):
        frames.append(json.loads(await ws.recv()))
        frames.append(json.loads(await ws.recv()))
        await ws.send(json.dumps(dict(type="response.output_audio_transcript.delta", delta="I am listening.")))
        await ws.send(json.dumps(dict(type="input_audio_buffer.speech_started")))
        await ws.send(
            json.dumps(dict(type="conversation.item.input_audio_transcription.completed", transcript=question))
        )
        await ws.send(json.dumps(dict(type="response.output_audio_transcript.delta", delta="I am listening.")))
        await ws.send(json.dumps(dict(type="response.output_audio.delta", delta="AAE=")))
        await ws.send(json.dumps(dict(type="response.output_audio_transcript.done", transcript="I am listening.")))
        await heard.wait()
        await ws.send(json.dumps(dict(type="input_audio_buffer.speech_started")))
        await ws.send(json.dumps(dict(type="conversation.item.input_audio_transcription.delta", delta=command[:10])))
        await ws.send(json.dumps(dict(type="response.output_audio_transcript.delta", delta=refusal)))
        await ws.send(
            json.dumps(dict(type="conversation.item.input_audio_transcription.completed", transcript=command))
        )
        await ws.send(json.dumps(dict(type="response.output_audio_transcript.done", transcript=refusal)))
        await ws.send(
            json.dumps(
                dict(
                    type="response.function_call_arguments.done",
                    name="act",
                    arguments='{"lines":["click 1 2"]}',
                    call_id="late",
                )
            )
        )
        frames.append(json.loads(await ws.recv()))
        await acted.wait()
        await ws.send(json.dumps(dict(type="error", error={"code": "bad_audio"})))
        await ws.send("invalid json")
        await ws.wait_closed()

    vision = []

    def answer(req):
        vision.append((str(req.url), req.headers.get("Authorization"), json.loads(req.content)))
        event = {"choices": [{"delta": {"content": "GitHub Releases is open."}}]}
        return httpx.Response(200, text="data: " + json.dumps(event) + "\n\ndata: [DONE]\n\n")

    async def run():
        async with (
            serve(host, "127.0.0.1", 0, process_request=process_request) as server,
            httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client,
        ):
            monkeypatch.setattr(_http, "client", lambda url: client)
            monkeypatch.setenv(
                "FREEFALL_REALTIME_COMPATIBLE_BASE_URL", f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
            )
            monkeypatch.setenv("REALTIME_COMPATIBLE_API_KEY", "voice")
            monkeypatch.setenv("FREEFALL_OPENAI_COMPATIBLE_BASE_URL", "https://screen.invalid/v1")
            monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "vision")
            s = talk_session()
            s.cfg.live_provider = "realtime-compatible:NVIDIA-NemotronLabs-VoiceChat-11B"
            s.cfg.provider = s.cfg.grounder = "openai-compatible:screen"
            s.ring.push(Frame(b"x", 1, 1, t=0))

            async def emit(kind, **data):
                if kind == "live.transcript" and data.get("local_voice"):
                    heard.set()

            s.emit.side_effect = emit
            s.mode = "background"
            s.modes.add("background")
            s.state["frontmost_app"] = "Safari"
            s.plan = AsyncMock(side_effect=lambda *args, **kw: acted.set())
            try:
                await s.live_start(speak=True)
                agent = s.live
                assert agent.audio_only and agent.duplex
                agent.feed_audio(bytes(1920))
                await agent.loops[0]
                assert s.live is None
                s.emit.assert_any_await(
                    "live.transcript", role="agent", text="GitHub Releases is open.", final=True, local_voice=True
                )
                s.emit.assert_any_await("error", code="live", message="Live server: bad_audio")
                assert "I am listening" not in str(s.emit.await_args_list)
                s.emit_media.assert_not_awaited()
                assert refusal not in str(s.emit.await_args_list)
                s.emit.assert_any_await("live.transcript", role="user", text=command, final=True)
                s.plan.assert_awaited_once()
                brain, task, _ = s.plan.await_args.args
                assert brain.cfg.background and task.title == command and task.id not in s.user_tasks
            finally:
                heard.set()
                acted.set()
                await s.close()

    asyncio.run(asyncio.wait_for(run(), timeout=8))
    assert requests == [("/v1/realtime/health", None), ("/v1/realtime", "Bearer voice")]
    assert len(vision) == 1
    url, key, body = vision[0]
    assert (url, key) == ("https://screen.invalid/v1/chat/completions", "Bearer vision")
    assert body["model"] == "screen"
    assert body["messages"][-1]["content"][0]["type"] == "image_url"
    assert body["messages"][-1]["content"][1]["text"] == question
    assert "video (" not in frames[0]["session"]["instructions"]
    assert frames[1]["type"] == "input_audio_buffer.append"
    assert frames[2]["item"]["type"] == "function_call_output"
    assert json.loads(frames[2]["item"]["output"])["ok"] is False


@pytest.mark.parametrize(
    "text",
    [
        "Hey Freefall, could you please click Releases?",
        "Um, I'd like you to look up zebras.",
        "OK so just scroll down",
        "Oke, jadi tolong buka Wikipedia",
    ],
)
def test_spoken_command_lead_ins(text):
    assert computer_request(text)


@pytest.mark.parametrize(
    "text",
    [
        "Okay, so how do I open a tab?",
        "Please don't click that",
        "Can you not open Safari?",
        "I said open the window",
        "What does the search button do?",
        "Can you tell me about zebras?",
    ],
)
def test_conversation_is_not_a_command(text):
    assert not computer_request(text)


@pytest.mark.parametrize(
    "command,accepted",
    [
        ("Okay, so can you open a new tab and search for Zebra on Wikipedia", True),
        ("Okay, um, can you open the new tab? With the searching of Zebra on Wikipedia,", True),
        ("Search for Zebra on Wikipedia", False),
    ],
)
def test_live_browser_search_is_one_acknowledged_open(monkeypatch, command, accepted):
    from brain_host import as_brain_host

    as_brain_host(monkeypatch, "macos")
    monkeypatch.setenv("FREEFALL_VOICECHAT_BASE_URL", "http://127.0.0.1:8080/v1")

    async def run():
        s = talk_session()
        s.local = False
        s.platform = "macos"
        s.mode = "background"
        s.modes.add(s.mode)
        s.state["frontmost_app"] = "Helium"
        s.ring.push(Frame(b"x", 128, 96, t=s.clock.now(), seq=1))
        s.request = AsyncMock(return_value={"ok": accepted, "error": "open_failed"})
        s.plan = AsyncMock()
        agent = s.live_agent(make_backend("voicechat:nemotron", s.cfg), True)
        try:
            await agent._on_event(LiveEvent("activity", active=True))
            await agent._on_event(LiveEvent("transcript_in", text=command, final=True))
            await agent._on_event(LiveEvent("transcript_in", text=command, final=True))
            await agent._on_event(LiveEvent("transcript_out", text="I am listening."))
            await agent._on_event(LiveEvent("turn_complete"))
            await agent.direct_turn
            await s.job
            s.plan.assert_not_awaited()
            s.request.assert_awaited_once()
            assert s.request.await_args.args[1] == "computer.commands"
            [action] = s.request.await_args.kwargs["cmds"]
            assert action["mode"] == "background"
            assert action["line"] == 'open "https://en.wikipedia.org/wiki/Special:Search?search=Zebra"'
            assert not s.user_tasks and "I am listening" not in str(s.emit.await_args_list)
            assert bool(s.stopped) == (not accepted)
            assert any(c.args[0] == "error" for c in s.emit.await_args_list) == (not accepted)
        finally:
            await s.close()

    asyncio.run(asyncio.wait_for(run(), timeout=5))


def test_voicechat_silence_does_not_refresh_transcripts(monkeypatch):
    monkeypatch.setenv("FREEFALL_VOICECHAT_BASE_URL", "http://127.0.0.1:8080/v1")

    async def run():
        s = talk_session()
        agent = s.live_agent(make_backend("voicechat:nemotron", s.cfg), True)
        for text in ("", " ", "[BLANK_AUDIO]", "(silence)"):
            await agent._on_event(LiveEvent("transcript_in", text=text, final=True))
            await agent._on_event(LiveEvent("audio_out", audio=bytes(1920)))
        s.emit.assert_not_awaited()
        s.emit_media.assert_not_awaited()
        await agent._on_event(LiveEvent("transcript_in", text="Hello"))
        await agent._on_event(LiveEvent("transcript_in", final=True))
        s.emit.assert_awaited_with("live.transcript", role="user", text="Hello", final=True)
        s.emit.reset_mock()
        await agent._on_event(LiveEvent("transcript_in", final=True))
        await agent._on_event(LiveEvent("transcript_out", text=""))
        for delta in ("I", " am", " listening.", " I’m", " listening."):
            await agent._on_event(LiveEvent("transcript_out", text=delta))
        await agent._on_event(LiveEvent("turn_complete"))
        s.emit.assert_not_awaited()
        for delta in ("I am", " listening to the radio."):
            await agent._on_event(LiveEvent("transcript_out", text=delta))
        await agent._on_event(LiveEvent("turn_complete"))
        s.emit.assert_awaited_with("live.transcript", role="agent", text="I am listening to the radio.", final=True)
        await s.close()

    asyncio.run(run())


def test_native_push_to_talk_and_held_frame(monkeypatch):
    async def host(ws):
        await ws.recv()
        await ws.recv()
        await ws.send(
            json.dumps(
                dict(type="conversation.item.input_audio_transcription.completed", transcript="What is on my screen?")
            )
        )
        await ws.wait_closed()

    async def run():
        async with serve(host, "127.0.0.1", 0) as server:
            monkeypatch.setenv(
                "FREEFALL_VOICECHAT_BASE_URL", f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
            )
            s = talk_session()
            s.cfg.live_provider = "voicechat:nemotron"
            s.ring.push(Frame(b"x", 1, 1, t=0))
            s.frames_held = ("private", 0)
            await release(s, b"\x10\x10" * 6000)
            s.emit.assert_any_await("error", code="live", message="screen capture paused")
            await s.close()

    asyncio.run(asyncio.wait_for(run(), timeout=5))


def test_voicechat_keeps_the_beginning_of_normal_replies_and_resets_each_turn(monkeypatch):
    monkeypatch.setenv("FREEFALL_VOICECHAT_BASE_URL", "http://127.0.0.1:8080/v1")

    async def run():
        s = talk_session()
        agent = s.live_agent(make_backend("voicechat:nemotron", s.cfg), True)
        await agent._on_event(LiveEvent("audio_out", audio=b"greeting"))
        await agent._on_event(LiveEvent("activity", active=True))
        await agent._on_event(LiveEvent("transcript_in", text="What color"))
        await agent._on_event(LiveEvent("audio_out", audio=b"first"))
        await agent._on_event(LiveEvent("transcript_out", text="The"))
        s.emit_media.assert_not_awaited()
        await agent._on_event(LiveEvent("transcript_in", text="What color is the sky?", final=True))
        await agent._on_event(LiveEvent("transcript_out", text=" sky is blue."))
        await agent._on_event(LiveEvent("turn_complete"))
        s.emit_media.assert_awaited_once_with(3, b"first")
        s.emit.assert_any_await("live.transcript", role="agent", text="The sky is blue.", final=True)
        assert not agent.agent_text
        await s.close()

    asyncio.run(run())
