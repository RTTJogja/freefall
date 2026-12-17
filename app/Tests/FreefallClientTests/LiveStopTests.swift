import Testing
@testable import FreefallClient

struct LiveStopTests {
    @Test func interruptionRequiresWholeWords() {
        #expect(LiveStopListener.isInterrupt("Stop!"))
        #expect(LiveStopListener.isInterrupt("berhenti"))
        #expect(!LiveStopListener.isInterrupt("unstoppable"))
        #expect(!LiveStopListener.isInterrupt("Actually"))
        #expect(AppleOnDeviceSpeech.request().requiresOnDeviceRecognition)
    }

    @Test func speechBurstsOnlyHoldOnce() {
        var edge = LiveSpeechEdge()
        let samples: [(Double, Double)] = [
            (0.02, 0), (0.6, 0.04), (0.6, 0.08), (0.7, 0.12), (0.01, 0.16),
            (0.7, 0.20), (0.6, 0.24), (0.6, 0.80), (0.6, 0.84)
        ]
        let bursts = samples.filter { edge.update(level: $0.0, now: $0.1) }.map { $0.1 }
        #expect(bursts == [0.08, 0.84])
    }
}
