# Freefall with a separate GPU computer

The Mac app runs the Freefall brain, capture and input locally. Run the inference services on the GPU computer. The installer contains no models.

1. Open the DMG on an Apple silicon Mac running macOS 14 or later and drag Freefall to Applications. This preview is ad-hoc signed and unnotarized. If you trust the download and macOS blocks it, check **System Settings → Privacy & Security → Open Anyway** after the first open attempt.
2. Finish onboarding with Demo if needed. In **Settings → Models**, keep the Brain address on the Mac and automatic startup enabled.
3. Select **OpenAI Compatible**. Enter your model server's HTTPS base URL, such as `https://gpu.example.com/v1`, and its optional bearer key. **Load models** requests only the model list. Select the exact vision model ID or enter it manually, then choose **Apply server**. Try a typed request in Dry Run first. The server must accept images and stream Chat Completions. Holo-3.1-4B is one candidate.
4. For voice, choose **NVIDIA VoiceChat** with a [NeMo-Speech.cpp VoiceChat server](https://github.com/NVIDIA/NeMo-Speech.cpp/blob/main/docs/s2s/README.md), or **OpenAI Realtime Compatible** with a server supporting Realtime WebSocket audio, image input and function calls. Enter its URL and optional key separately and apply it. A Chat Completions endpoint alone cannot handle Live. VoiceChat receives audio and tool results. Freefall locates controls through macOS accessibility and can send screenshots to the selected screen model.
5. For **push to talk**, leave Live off. With the custom screen provider and **OpenAI Realtime Compatible** selected, Freefall uses the Realtime model when no speech transcriber is active. Check **Settings → Voice** for the model name and approve the server if prompted. Hold the talk shortcut, speak, and release. Freefall sends that recording and up to one screen snapshot to the voice server, then closes the connection after the reply. The server must support manual turns with turn detection disabled, audio buffer commit and response creation. A separate transcription model is optional. An explicitly configured transcriber or on-device speech takes priority.
6. Enable **Voice → Speak replies** for audible feedback. Turn on **Live** in the popover for continuous conversation. A setting that keeps microphone audio on the Mac prevents both remote voice modes. Native NVIDIA VoiceChat also supports push to talk when transcription is off. Freefall sends the recording followed by generated silence while the server answers. Choosing the custom screen provider disables implicit hosted speech transcription and safety checks. Explicitly configured services still apply.

## NVIDIA VoiceChat with a separate screen model

Choose **NVIDIA VoiceChat** for a native NeMo-Speech.cpp server. Apply its own URL and key, which are saved separately for each provider. Keep the vision server under **OpenAI Compatible**. When Live is on, look for **VoiceChat · Vision on request**. Ask “What is on my screen?” VoiceChat receives audio and tool results. The screen model answers visual questions from a snapshot. The voice server receives no video. Freefall routes common screen questions directly from the completed transcript to the vision model. With Speak replies enabled, macOS reads those answers aloud. Spoken computer commands use the current action mode and confirmation rules.

Existing **OpenAI Realtime Compatible** profiles with the NemotronLabs-VoiceChat model ID check the same server’s `/v1/realtime/health` endpoint without credentials. If it identifies the native NVIDIA service, Freefall uses its audio and tool protocol with the original profile’s key. For a gateway that hides the health endpoint, choose **NVIDIA VoiceChat** explicitly if the server uses the native protocol.

Try “Search for Zebra on Wikipedia” in Live. When you name Wikipedia, YouTube, Google, Bing or DuckDuckGo and give a simple search term, Freefall asks macOS to open one search link. This uses the default browser or the browser you selected for private capture. Your browser decides whether to open a tab or window. A completed step means the browser accepted the link. It does not verify that the page loaded. Requests with additional steps still go to the planner.

## Hands-free VoiceChat

In **Settings → Models**, apply the screen and VoiceChat servers first. For quicker interruptions, enable **Fast interruption on this Mac** before starting Live. Allow Speech Recognition when macOS asks. The extra listener uses on-device recognition only. If the selected language or permission is unavailable, remote voice commands still work. A new burst of speech briefly holds queued input. Say “Stop” or “Cancel” to cancel work and keep listening. Esc twice ends Live. A stop cannot undo an action already sent.

Under **System 1 · Live decisions**, optionally enter an HTTPS base ending in `/v1`, the model ID (for example `laya:multilingual`) and the server's own API key. Choose **Load models**, then **Apply server**. Keep the Brain address local. The server must accept Jev-style choice questions at `POST /v1/systemone` with per-option probabilities. A Chat Completions endpoint alone cannot answer these questions. Use a private authenticated server such as Ollaya with a warm model. Its first request after restart can exceed the 650 ms decision budget.

The decision server can receive partial spoken requests and matching Accessibility control names, including potentially sensitive titles. Freefall omits screenshots and field values from these requests. Only the Mac executes commands. Freefall checks the target again and applies the current mode and normal confirmation rules. A timeout or weak match leaves the request to the configured planner. A moved target stops the action. **Disable System 1** removes this route.

Try these in Background mode with Accessibility and Screen Recording enabled.

- Say “Scroll down and then search for zebras on Wikipedia”. Freefall can start scrolling as you continue speaking.
- Say “Open a new tab and search for zebras on Wikipedia”. Freefall waits briefly for the search phrase to avoid opening a spare tab, then hands one URL to the browser. It reports whether it found a matching tab. The browser controls tab reuse.
- Within 45 seconds, say “Actually, search for lions”. Freefall reuses the recently acknowledged site. This can open another tab if the first search already ran.
- Say “Focus Search” for a uniquely named input. Freefall can focus it on stable partial speech. For “Click Releases”, it prepares a selection while you speak and waits for the completed request before clicking.

Early execution requires native VoiceChat streaming partial transcripts. Long or ambiguous requests and actions such as sending or deleting wait for a completed request. Voice recognition, network delay, safety checks and browser loading all affect perceived speed.

## If the servers only offer HTTP

For a GPU machine running SSH, forward both loopback ports in a Terminal window on your Mac. Replace the username, host and ports with your own. Keep the tunnel open while using Freefall.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8000:127.0.0.1:8000 -L 127.0.0.1:8080:127.0.0.1:8080 user@gpu-host
```

Use `http://127.0.0.1:8000/v1` for the screen server and `http://127.0.0.1:8080/v1` for VoiceChat. Loopback addresses appear local to Freefall even when SSH forwards data to another computer. Only forward to a host you trust. Use HTTPS for direct remote connections. Keep credentials out of URLs. Keys are saved separately for each address and protocol in the login Keychain.
