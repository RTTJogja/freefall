import Foundation
import Testing
@testable import FreefallApp
@testable import FreefallCore

@MainActor
struct ModelServerTests {
    @Test func decisionsAreOptionalAndAddressScoped() {
        let s = onboardingState()
        let server = ModelServer.systemOne
        s.liveProvider = "voicechat:nemotron"
        let base = "https://decision.lan/v1"
        #expect(server.base(base + "/systemone") == base)
        #expect(server.base("wss://decision.lan") == nil)
        s.serverURLs[server.rawValue] = base
        #expect(s.serverEnvironment[server.urlName] == nil)
        s.decisionModel = "laya:multilingual"
        #expect(s.serverEnvironment["FREEFALL_SYSTEMONE_BASE_URL"] == base)
        #expect(s.serverEnvironment["FREEFALL_SYSTEMONE_MODEL"] == s.decisionModel)
        #expect(s.serverKeyAccounts["SYSTEMONE_API_KEY"] == server.account(base))
        #expect(s.recipients(includeLive: true).contains("the System 1 server at decision.lan"))
        #expect(!s.recipients(includeLive: false).contains("the System 1 server at decision.lan"))
        let list = Data(#"{"models":[{"name":"laya:multilingual"}]}"#.utf8)
        #expect(ModelServerEditor.modelIDs(list, server: server) == ["laya:multilingual"])
        s.decisionModel = ""
        #expect(s.serverKeyAccounts[server.keyName] == nil)
    }

    @Test func validatesServerURLs() {
        let server = ModelServer.screen
        #expect(server.base(" https://gpu.lan:8443/ ") == "https://gpu.lan:8443/v1")
        #expect(server.base("https://gpu.lan/api/v1/chat/completions/") == "https://gpu.lan/api/v1")
        #expect(server.base("http://127.0.0.1:8000/v1") == "http://127.0.0.1:8000/v1")
        #expect(ModelServer.voiceChat.base("ws://localhost:8080/v1/realtime") == "http://localhost:8080/v1")
        #expect(ModelServer.realtime.base("wss://gpu.lan/v1/realtime") == "https://gpu.lan/v1")
        for raw in ["", "http://gpu.lan/v1", "https://gpu.lan:99999", "https://key@host/v1", "https://x?key=y",
                    "https://host/#fragment", "https://a b", "wss://host/v1", "file:///tmp"] {
            #expect(server.base(raw) == nil)
        }
    }

    @Test func realtimeTalkRequiresConsentAndPreservesTranscription() {
        let s = onboardingState()
        s.provider = ModelServer.provider
        s.liveProvider = "realtime-compatible:voice/one"
        s.serverURLs = ["openai-compatible": "https://screen.lan/v1", "realtime-compatible": "https://mic.lan/v1"]
        s.consent = Disclosure.Consent(accepted: Set(s.shownRecipients))
        #expect(s.realtimeTalk == nil)
        s.brainReportsSTT = "off"
        #expect(s.realtimeTalk == s.liveProvider)
        #expect(s.shownRecipients.contains("the Realtime server at mic.lan"))
        #expect(!s.disclosureAccepted)
        s.acceptDisclosure()
        #expect(s.disclosureAccepted)
        #expect(!s.live && !s.listening)
        s.voiceLocal = true
        #expect(s.realtimeTalk == nil)
        s.voiceLocal = false
        s.brainReportsVoiceLocal = true
        #expect(s.realtimeTalk == nil)
        s.brainReportsVoiceLocal = false
        s.brainReportsSTT = "openai-compatible:whisper"
        #expect(s.realtimeTalk == nil)
        s.brainReportsSTT = "off"
        s.liveProvider = "voicechat:nemotron"
        #expect(s.realtimeTalk == s.liveProvider)
        s.liveProvider = LiveProviders.appDefault
        #expect(s.realtimeTalk == nil)
    }

    @Test func separateHostsAndKeys() {
        let s = onboardingState()
        s.provider = ModelServer.provider
        s.model = "Hcompany/Holo-3.1-4B"
        s.liveProvider = LiveProviders.forApp("voicechat:nemotron")
        s.serverURLs = ["openai-compatible": "https://screen.lan/v1", "voicechat": "https://mic.lan/v1"]
        #expect(s.serverEnvironment["FREEFALL_OPENAI_COMPATIBLE_BASE_URL"] == "https://screen.lan/v1")
        #expect(s.serverEnvironment["FREEFALL_VOICECHAT_BASE_URL"] == "https://mic.lan/v1")
        #expect(s.serverEnvironment["FREEFALL_GROUNDER"] == "openai-compatible:Hcompany/Holo-3.1-4B")
        #expect(s.brainArguments.contains("--only-named-hosted"))
        #expect(s.notesRecipient == "the model server at screen.lan")
        #expect(!s.recipients(includeLive: false).contains("the VoiceChat server at mic.lan"))
        #expect(s.recipients(includeLive: true).contains("the VoiceChat server at mic.lan"))
        let oldKeys = s.serverKeyAccounts
        #expect(oldKeys.count == 2)
        s.serverURLs["voicechat"] = "https://second.lan/v1"
        #expect(oldKeys["VOICECHAT_API_KEY"] != s.serverKeyAccounts["VOICECHAT_API_KEY"])
        #expect(oldKeys["OPENAI_COMPATIBLE_API_KEY"] == s.serverKeyAccounts["OPENAI_COMPATIBLE_API_KEY"])
        s.liveProvider = LiveProviders.forApp("realtime-compatible:live")
        #expect(s.serverKeyAccounts["REALTIME_COMPATIBLE_API_KEY"] != nil)
        #expect(s.serverKeyAccounts["VOICECHAT_API_KEY"] == nil)
        s.provider = "Local"
        #expect(s.serverEnvironment["FREEFALL_GROUNDER"] == "")
        #expect(s.serverKeyAccounts["OPENAI_COMPATIBLE_API_KEY"] == nil)
    }
}
