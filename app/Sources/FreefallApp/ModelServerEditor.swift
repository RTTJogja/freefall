import FreefallClient
import FreefallCore
import SwiftUI

private final class RefuseRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

/// Edits stay local until Apply. A model list request sends no frame, prompt or audio.
struct ModelServerEditor: View {
    @ObservedObject var state: AppState
    let server: ModelServer
    @ViewState private var address = ""
    @ViewState private var model = ""
    @ViewState private var key = ""
    @ViewState private var status = ""
    @ViewState private var models: [String] = []
    @ViewState private var busy = false
    @ViewState private var hasKey = false
    @ViewState private var removeKey = false

    private var base: String? { server.base(address) }
    private var modelID: String { model.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var token: String { key.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        Section(header: FormHeader(server == .systemOne ? "System 1 · Live decisions" : server == .screen ? "Screen and planning" : "Live server")) {
            if server == .screen {
                Text("Active: \(state.providerSpec)").font(T.callout).foregroundStyle(P.ink2)
            }
            TextField("Base URL", text: $address, prompt: Text("https://gpu.example.com/v1"))
                .font(T.mono).disabled(busy)
                .onChange(of: address) { _, _ in
                    removeKey = false
                    key = ""
                    status = ""
                    models = []
                    hasKey = base.map { KeychainStore.has(account: server.account($0)) } ?? false
                }
            if server != .voiceChat {
                TextField("Model ID", text: $model).font(T.mono)
            }
            SecureField(hasKey ? "Replace saved key (optional)" : "API key (optional)", text: $key)
            if hasKey {
                LabeledContent("Key saved for this address") {
                    Button("Remove key on Apply") { hasKey = false; removeKey = true; key = ""; status = "Apply to remove the saved key." }
                }
            }
            if server == .screen || server == .systemOne {
                HStack {
                    Button(busy ? "Checking…" : "Load models") { Task { await loadModels() } }
                        .disabled(base == nil || busy)
                    if !models.isEmpty {
                        Menu("Choose model") {
                            ForEach(models, id: \.self) { id in Button(id) { model = id } }
                        }
                    }
                }
                if server == .systemOne {
                    Text("Optional Jev-compatible server. Receives spoken text and control names for Live, never screenshots. Safety checks stay separate.")
                        .font(T.callout).foregroundStyle(P.ink2)
                    if !state.decisionModel.isEmpty {
                        Button("Disable System 1") {
                            state.endLive(notify: true)
                            state.decisionModel = ""
                            state.applyBrainSettings()
                            status = "Disabled"
                        }
                    }
                } else {
                    Text("Choose a vision model that accepts screenshots via Chat Completions. You can also enter its ID manually.")
                    .font(T.callout).foregroundStyle(P.ink2)
                }
            } else {
                Text(server == .voiceChat
                    ? "VoiceChat hears your microphone. When you ask about the screen, Freefall sends a snapshot to the separate vision model. Enable Speak replies in Voice for audio."
                    : "Requires a Realtime WebSocket with audio, images and tools. When speech transcription is off, push to talk uses this server on release. Live listens continuously.")
                    .font(T.callout).foregroundStyle(P.ink2)
            }
            Text("Use HTTPS on another computer or HTTP through a localhost tunnel. Keep the Brain address on this Mac.")
                .font(T.callout).foregroundStyle(P.ink2)
            if base == nil {
                Text("Enter a valid server URL without credentials, query or fragment.").foregroundStyle(.red)
            }
            HStack {
                Button("Apply server") { apply() }
                    .disabled(base == nil || modelID.isEmpty || busy || modelID.contains(where: { $0.isNewline }))
                Text(status).font(T.callout).textSelection(.enabled)
            }
        }
        .onAppear {
            address = state.brainBaseURL(vendor: server.rawValue) ?? server.defaultURL
            switch server {
            case .screen: model = state.provider == ModelServer.provider ? state.model :
                (state.defaults.string(forKey: "screenServerModel") ?? BrainLaunch.provider(named: ModelServer.provider).defaultModel)
            case .realtime: model = state.defaults.string(forKey: "realtimeServerModel") ?? ""
            case .systemOne: model = state.decisionModel.isEmpty ? "laya:multilingual" : state.decisionModel
            case .voiceChat: model = "NVIDIA-NemotronLabs-VoiceChat-11B"
            }
        }
    }

    private func apply() {
        guard let base else { return }
        let account = server.account(base)
        if !token.isEmpty {
            guard KeychainStore.save(token, account: account) else { status = "Could not save key."; return }
            hasKey = true
        } else if removeKey, !KeychainStore.delete(account: account) {
            status = "Could not remove key."
            return
        }
        key = ""
        removeKey = false
        state.endLive(notify: true)
        state.serverURLs[server.rawValue] = base
        if server == .systemOne {
            state.decisionModel = modelID
        } else if server == .screen {
            state.defaults.set(modelID, forKey: "screenServerModel")
            state.provider = ModelServer.provider
            state.model = modelID
        } else {
            if server == .realtime { state.defaults.set(modelID, forKey: "realtimeServerModel") }
            state.liveProvider = server.rawValue + ":" + modelID
        }
        switch server {
        case .systemOne: status = "Saved. Turn on Live to use System 1."
        case .screen: status = "Saved. Ready to try a task."
        case .realtime: status = "Saved. Check Settings → Voice for push to talk, or turn on Live."
        case .voiceChat: status = "Saved. Hold the talk keys or turn on Live."
        }
        if state.session != nil && !state.disclosureAccepted {
            state.connect()  // closes the old session and asks before any capture for the new host
        } else {
            state.applyBrainSettings()
        }
    }

    static func modelIDs(_ data: Data, server: ModelServer) -> [String] {
        if server == .systemOne,
           let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let rows = object["models"] as? [[String: Any]] {
            return Array(Set(rows.compactMap { $0["name"] as? String })).sorted()
        }
        return Array(Set(AppState.ollamaModelNames(data) ?? [])).sorted()
    }

    @MainActor private func loadModels() async {
        guard let base, let url = URL(string: base + "/models") else { return }
        busy = true
        defer { busy = false }
        models = []
        var request = URLRequest(url: url, timeoutInterval: 10)
        let secret = token.isEmpty && hasKey ? KeychainStore.read(account: server.account(base)) ?? "" : token
        if !secret.isEmpty { request.setValue("Bearer " + secret, forHTTPHeaderField: "Authorization") }
        let config = URLSessionConfiguration.ephemeral
        config.httpShouldSetCookies = false
        config.urlCredentialStorage = nil
        if Disclosure.isLoopback(host: url.host ?? "") { config.connectionProxyDictionary = [:] }
        let session = URLSession(configuration: config, delegate: RefuseRedirects(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        do {
            let (data, response) = try await session.data(for: request)
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200 else { status = "HTTP \(code). Check the URL or key."; return }
            models = Self.modelIDs(data, server: server)
            status = models.isEmpty ? "No models listed. Enter the ID manually." : "Received \(models.count) model IDs."
        } catch { status = "Cannot reach server. Check the URL and certificate." }
    }
}
