import Foundation
import Speech

/// A second, local path for interruption. Never starts a computer action or
/// sends recognition results to the brain. All access is on the main queue.
public final class LiveStopListener {
    private var generation = UUID()
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var recognizer: SFSpeechRecognizer?
    private var lastWord = -1
    private var failures = 0
    public var interrupt: () -> Void = {}

    public init() {}

    public func start(locale: Locale) {
        stop()
        let ticket = generation
        guard let local = SFSpeechRecognizer(locale: locale), local.supportsOnDeviceRecognition else { return }
        Task { @MainActor [weak self] in
            guard await AppleOnDeviceSpeech().authorize(), let self, self.generation == ticket else { return }
            self.recognizer = local
            self.listen()
        }
    }

    public func stop() {
        generation = UUID()
        request?.endAudio()
        task?.cancel()
        task = nil
        request = nil
        recognizer = nil
        failures = 0
    }

    public func feed(_ pcm: Data) {
        guard let request, let buffer = AppleOnDeviceSpeech.buffer(pcm) else { return }
        request.append(buffer)
    }

    static func isInterrupt(_ word: String) -> Bool {
        ["stop", "cancel", "pause", "berhenti", "batal"]
            .contains(word.lowercased().trimmingCharacters(in: .punctuationCharacters))
    }

    private func listen() {
        guard let recognizer, recognizer.supportsOnDeviceRecognition else { return }
        let stream = AppleOnDeviceSpeech.request()
        stream.shouldReportPartialResults = true
        stream.contextualStrings = ["Stop", "Cancel"]
        request = stream
        lastWord = -1
        let ticket = generation
        task = recognizer.recognitionTask(with: stream) { [weak self] result, error in
            DispatchQueue.main.async {
                guard let self, self.generation == ticket else { return }
                if let segments = result?.bestTranscription.segments, let word = segments.last {
                    self.failures = 0
                    if segments.count > self.lastWord, Self.isInterrupt(word.substring) {
                        self.lastWord = segments.count
                        self.interrupt()
                    }
                }
                guard error != nil || result?.isFinal == true else { return }
                self.generation = UUID()
                let next = self.generation
                self.request?.endAudio()
                self.request = nil
                self.task = nil
                if error != nil { self.failures = min(6, self.failures + 1) }
                let delay = error == nil ? 0 : min(10, 0.25 * Double(1 << self.failures))
                DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
                    guard let self, self.generation == next else { return }
                    self.listen()
                }
            }
        }
    }
}

/// One edge per burst. Do not hold input on each frame of a long sentence.
struct LiveSpeechEdge {
    private var lastSound = -Double.infinity
    private var loud = 0
    private var armed = true

    mutating func update(level: Double, now: Double) -> Bool {
        if now - lastSound > 0.45 { armed = true; loud = 0 }
        guard level >= 0.32 else { loud = 0; return false }
        lastSound = now
        loud += 1
        guard armed, loud >= 2 else { return false }
        armed = false
        return true
    }
}
