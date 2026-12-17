import CryptoKit
import Foundation

/// A model host is independent of the Mac's Freefall brain. Each protocol
/// has its own endpoint and its own Keychain account per address.
public enum ModelServer: String, CaseIterable, Sendable {
    case screen = "openai-compatible"
    case realtime = "realtime-compatible"
    case voiceChat = "voicechat"
    case systemOne = "systemone"

    public static let provider = "OpenAI Compatible"

    public var keyName: String { rawValue.uppercased().replacingOccurrences(of: "-", with: "_") + "_API_KEY" }
    public var urlName: String { "FREEFALL_" + rawValue.uppercased().replacingOccurrences(of: "-", with: "_") + "_BASE_URL" }
    public var defaultURL: String { self == .systemOne ? "http://127.0.0.1:11435/v1" : self == .screen ? "http://127.0.0.1:8000/v1" : "http://127.0.0.1:8080/v1" }

    public func account(_ base: String) -> String {
        let hash = SHA256.hash(data: Data(base.utf8)).map { String(format: "%02x", $0) }.joined()
        return keyName + "." + hash
    }

    /// Store the HTTP base used by the brain, even for pasted WebSocket URLs.
    public func base(_ value: String) -> String? {
        let raw = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.contains("\\"), !raw.contains("%"), !raw.contains(where: { $0.isWhitespace }),
              var parts = URLComponents(string: raw), let scheme = parts.scheme?.lowercased(),
              parts.query == nil, parts.fragment == nil, (1...65535).contains(parts.port ?? 443) else { return nil }
        if (self == .voiceChat || self == .realtime) && ["ws", "wss"].contains(scheme) {
            parts.scheme = scheme == "wss" ? "https" : "http"
        } else { parts.scheme = scheme }
        while parts.path.hasSuffix("/") { parts.path.removeLast() }
        let suffix = self == .systemOne ? "/systemone" : self == .screen ? "/chat/completions" : "/realtime"
        if parts.path.hasSuffix(suffix) { parts.path.removeLast(suffix.count) }
        if parts.path.isEmpty { parts.path = "/v1" }
        guard let url = parts.url?.absoluteString, KeyCheck.brainAllows(baseURL: url) else { return nil }
        return url
    }
}
