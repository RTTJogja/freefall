"""Self-hosted Live servers. No borrowed OpenAI credentials or cloud fallback."""

from __future__ import annotations

import ssl
from urllib.parse import urlencode

import certifi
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
            proxy=ws_proxy(url),
        )


class RealtimeChat(CompatibleRealtime):
    max_fps = 1.0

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


def create(model, config, *, vendor, push_to_talk=False, **kw):
    base = config.base_url(vendor)
    if not base or "?" in base or "#" in base:
        raise ProviderError(f"set a base URL without query or fragment for {vendor}")
    if not model:
        raise ProviderError(f"set a model for {vendor}")
    cls = VoiceChat if vendor == "voicechat" else RealtimeChat
    if push_to_talk:
        cls = RealtimeTurn
    backend = cls(model, api_key=config.api_key(vendor), base_url=base, transcribe=None, **kw)
    backend.name = f"{vendor}:{model}"
    return backend
