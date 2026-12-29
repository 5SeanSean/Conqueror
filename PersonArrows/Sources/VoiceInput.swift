import AVFoundation
import Speech
import SwiftUI

/// Listens on the phone. "Stop" is sent the moment it's heard. Anything else is sent only after
/// the wake word ("robot, ..."), or shortly after the robot has spoken, so it can ask questions.
final class VoiceInput: NSObject, ObservableObject {

    @Published var on = false
    @Published var hearing = ""
    @Published var problem = ""

    static let WAKE = "robot"
    static let PAUSE = 1.1          // seconds of silence that end a command
    static let ANSWER_WINDOW = 8.0  // seconds after the robot speaks when no wake word is needed

    private weak var link: RobotLink?
    private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
    private let engine = AVAudioEngine()
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var round = 0
    private var pause: DispatchWorkItem?
    private var answerUntil = Date.distantPast
    private var stopSent = false

    func attach(_ link: RobotLink) {
        self.link = link
        link.onSay = { [weak self] in
            guard let self = self, self.on else { return }
            self.answerUntil = Date().addingTimeInterval(VoiceInput.ANSWER_WINDOW)
            self.listen()                               // throw away anything it heard itself say
        }
    }

    func toggle() { on ? stop() : start() }

    private func start() {
        problem = ""
        SFSpeechRecognizer.requestAuthorization { auth in
            AVAudioSession.sharedInstance().requestRecordPermission { mic in
                DispatchQueue.main.async {
                    guard auth == .authorized, mic else { self.problem = "Allow mic and speech in Settings"; return }
                    self.begin()
                }
            }
        }
    }

    private func begin() {
        guard let r = recognizer, r.isAvailable else { problem = "Speech isn't available"; return }
        do {
            let a = AVAudioSession.sharedInstance()
            try a.setCategory(.playAndRecord, mode: .voiceChat, options: [.defaultToSpeaker, .allowBluetooth])
            try a.setActive(true)
            let input = engine.inputNode
            let format = input.outputFormat(forBus: 0)
            guard format.sampleRate > 0 else { problem = "No microphone"; return }
            input.removeTap(onBus: 0)
            input.installTap(onBus: 0, bufferSize: 1024, format: format) { [weak self] buffer, _ in
                self?.request?.append(buffer)
            }
            engine.prepare()
            try engine.start()
            on = true
            listen()
        } catch {
            problem = "Mic error: " + error.localizedDescription
            stop()
        }
    }

    func stop() {
        on = false
        hearing = ""
        round += 1
        pause?.cancel()
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        request?.endAudio()
        task?.cancel()
        request = nil
        task = nil
    }

    /// Start a fresh recognition round.
    private func listen() {
        guard on, let r = recognizer else { return }
        round += 1
        let mine = round
        pause?.cancel()
        task?.cancel()
        hearing = ""
        stopSent = false
        let q = SFSpeechAudioBufferRecognitionRequest()
        q.shouldReportPartialResults = true
        q.requiresOnDeviceRecognition = r.supportsOnDeviceRecognition
        request = q
        task = r.recognitionTask(with: q) { [weak self] result, error in
            DispatchQueue.main.async {
                guard let self = self, self.on, mine == self.round else { return }
                if let text = result?.bestTranscription.formattedString, !text.isEmpty { self.heard(text) }
                if error != nil || result?.isFinal == true {
                    self.round += 1
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { self.listen() }
                }
            }
        }
    }

    private func heard(_ text: String) {
        let words = text.lowercased().split { !$0.isLetter && $0 != "'" }.map(String.init)
        if !stopSent, words.contains(where: { ["stop", "halt", "freeze"].contains($0) }) {
            stopSent = true
            link?.sendStop()
        }
        guard link?.speaking != true, text != hearing else { return }
        hearing = text
        pause?.cancel()
        let work = DispatchWorkItem { [weak self] in self?.finish(text) }
        pause = work
        DispatchQueue.main.asyncAfter(deadline: .now() + VoiceInput.PAUSE, execute: work)
    }

    private func finish(_ text: String) {
        defer { listen() }
        guard !stopSent else { return }
        if let r = text.range(of: VoiceInput.WAKE, options: .caseInsensitive) {
            let command = text[r.upperBound...].trimmingCharacters(in: CharacterSet(charactersIn: " ,.!?"))
            if command.isEmpty { answerUntil = Date().addingTimeInterval(VoiceInput.ANSWER_WINDOW) } else { link?.sendSpeech(command) }
        } else if Date() < answerUntil {
            link?.sendSpeech(text)
        }
    }
}
