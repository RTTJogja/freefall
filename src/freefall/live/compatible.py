"""Self-hosted Live servers. No borrowed OpenAI credentials or cloud fallback."""

from __future__ import annotations

import asyncio
import json
import ssl
from urllib.parse import urlencode

import certifi
import httpx
from websockets.asyncio.client import connect

from ..config import ws_proxy
from ..providers.base import ProviderError
from .openai import OpenAIRealtimeBackend


class DirectConnect(connect):
    """A redirect must never move the microphone or key to a different server."""

    def process_redirect(self, exc: Exception) -> Exception:
        return exc


class CompatibleRealtime(OpenAIRealtimeBackend):
    vendor = "realtime-compatible"
    requires_key = False

    def url(self):
        prefix, path = self.base_url.split("://", 1)
        return ("wss" if prefix.lower() == "https" else "ws") + "://" + path + "/realtime"

    def _connection(self, url: str):
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        return DirectConnect(
            url,
            ssl=ssl.create_default_context(cafile=certifi.where()) if url.startswith("wss:") else None,
            additional_headers=headers,
            max_size=16 << 20,
            close_timeout=1 if self.vendor == "voicechat" else 10,
            proxy=ws_proxy(url),
        )


class RealtimeChat(CompatibleRealtime):
    max_fps = 1.0

    @property
    def audio_only(self):
        # Even a gateway translating the wire protocol cannot give the
        # VoiceChat model image input. Keep screenshots on the vision path.
        return (
            self.model.lower()
            .split("/")[-1]
            .startswith(("nemotron-voicechat", "nvidia-nemotronlabs-voicechat", "nemotronlabs-voicechat"))
        )

    def url(self):
        return super().url() + "?" + urlencode({"model": self.model})


class RealtimeTurn(RealtimeChat):
    """A single push-to-talk recording, with explicit turn boundaries."""

    def session_update(self, system, tools):
        update = super().session_update(system, tools)
        update["session"]["audio"]["input"]["turn_detection"] = None
        return update

    async def submit(self, pcm):
        for offset in range(0, len(pcm), 48000):
            await self.send_audio(pcm[offset : offset + 48000], 24000)
        await self._send({"type": "input_audio_buffer.commit"})
        await self.respond()

    async def send_tool_result(self, call_id, name, result):
        # Ask for one follow-up after all the calls in this response.
        await self._send_result(call_id, result)

    async def respond(self):
        await self._send({"type": "response.create"})


class VoiceChat(CompatibleRealtime):
    """NeMo-Speech.cpp's Riva protocol accepts audio and tool results only."""

    vendor = "voicechat"
    max_fps = 0.0
    full_duplex = True
    audio_only = True
    function_call_event = "response.function_call_arguments.done"

    def session_update(self, system, tools):
        return {
            "type": "session.update",
            "session": {
                "audio": {"input": {"format": "pcm16"}, "output": {"format": "pcm16"}},
                "instructions": system,
                "tools": super().session_update(system, tools)["session"]["tools"],
            },
        }

    async def send_frame(self, frame, note=""):
        return False

    async def send_text(self, text):
        # No text input channel for unsolicited task completion notes.
        return

    async def send_tool_result(self, call_id, name, result):
        await self._send_result(call_id, result)


async def resolve_voicechat(backend):
    """An existing Realtime profile may point directly at NeMo-Speech.cpp.
    Probe only the selected address, without credentials or redirects. A
    gateway serving the same model may still speak standard Realtime.
    """
    if not isinstance(backend, RealtimeChat) or not backend.audio_only:
        return backend
    try:
        async with asyncio.timeout(2), httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            async with client.stream("GET", backend.base_url + "/realtime/health") as response:
                if response.status_code != 200:
                    return backend
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 8192:
                        return backend
                health = json.loads(data)
    except (TimeoutError, httpx.HTTPError, ValueError):
        return backend
    if not isinstance(health, dict) or health.get("service") != "nemotron-voicechat-websocket-server":
        return backend
    native = VoiceChat(
        backend.model, api_key=backend._key, base_url=backend.base_url, speak=backend.speak, transcribe=None
    )
    native.name = backend.name  # preserve the user's selected profile and its credential scope
    return native


def create(model, config, *, vendor, push_to_talk=False, **kw):
    base = config.base_url(vendor)
    if not base or "?" in base or "#" in base:
        raise ProviderError(f"set a base URL without query or fragment for {vendor}")
    if not model:
        raise ProviderError(f"set a model for {vendor}")
    cls = VoiceChat if vendor == "voicechat" else RealtimeChat
    if push_to_talk and vendor == "realtime-compatible":
        cls = RealtimeTurn
    backend = cls(model, api_key=config.api_key(vendor), base_url=base, transcribe=None, **kw)
    backend.name = f"{vendor}:{model}"
    return backend
