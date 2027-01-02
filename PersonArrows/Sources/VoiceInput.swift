import AVFoundation
import Speech
import SwiftUI
import UIKit

/// Listens whenever the robot is connected, and sends what you say once you pause. "Stop" is sent the
/// moment it's heard. If "only when I say Robot" is on, other speech is ignored, except for a few
/// seconds after the robot has spoken, so you can answer its questions.
final class VoiceInput: NSObject, ObservableObject {

    @Published var on = false
    @Published var hearing = ""
    @Published var problem = ""

    /// The mic button's last setting. On until someone turns it off.
    private(set) var wanted = UserDefaults.standard.object(forKey: "micWanted") as? Bool ?? true
    private var needsName: Bool { UserDefaults.standard.bool(forKey: "needsName") }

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
    private var starting = false
    private var watchdog: Timer?
    private var lastSound = Date()          // when the mic last delivered audio
    private var restarts = 0
    // For the robot's timing log: when you last made a sound, and when the words last changed.
    private var lastLoud = Date.distantPast
    private var lastWords = Date.distantPast
    private var floor: Float = 0.01        // how loud the room is

    func attach(_ link: RobotLink) {
        self.link = link
        link.onMic = { [weak self] in self?.set($0) }
        link.onSay = { [weak self] in
            guard let self = self, self.on else { return }
            self.answerUntil = Date().addingTimeInterval(VoiceInput.ANSWER_WINDOW)
            self.listen()                               // throw away anything it heard itself say
        }
    }

    func toggle() { set(!on) }

    /// From the mic button here or in the hub.
    func set(_ want: Bool) {
        wanted = want
        UserDefaults.standard.set(want, forKey: "micWanted")
        if want && !on { start() }
        if !want && on { stop() }
    }

    /// Follows the connection: listen while connected, if the mic button is on.
    func connection(_ connected: Bool) {
        if connected && wanted && !on { start() }
        if !connected && on { stop() }
    }

    private func start() {
        guard !starting else { return }
        starting = true
        problem = ""
        SFSpeechRecognizer.requestAuthorization { auth in
            AVAudioSession.sharedInstance().requestRecordPermission { mic in
                DispatchQueue.main.async {
                    self.starting = false
                    guard auth == .authorized, mic else { self.problem = "Allow mic and speech in Settings"; return }
                    guard self.wanted else { return }         // turned off again while asking
                    self.begin()
                }
            }
        }
    }

    private func begin() {
        guard let r = recognizer, r.isAvailable else { problem = "Speech isn't available"; return }
        do {
            link?.micOn = true
            try RobotAudio.configure(mic: true)
            engine.stop()
            let input = engine.inputNode
            let format = input.outputFormat(forBus: 0)
            guard format.sampleRate > 0 else { stop(); problem = "No microphone"; return }
            input.removeTap(onBus: 0)
            input.installTap(onBus: 0, bufferSize: 1024, format: format) { [weak self] buffer, _ in
                self?.request?.append(buffer)
                self?.lastSound = Date()
                self?.measure(buffer)
            }
            lastSound = Date()
            engine.prepare()
            try engine.start()
            on = true
            listen()
            watch()
        } catch {
            stop()
            problem = "Mic error: " + error.localizedDescription
        }
    }

    /// iOS can halt the mic by itself: a call, Siri, or the sound route changing. Bring it back.
    private func watch() {
        watchdog?.invalidate()
        watchdog = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            guard let self = self, self.on, UIApplication.shared.applicationState == .active else { return }
            let deaf = Date().timeIntervalSince(self.lastSound) > 1.5
            guard !self.engine.isRunning || deaf else { return }
            self.restarts += 1
            self.link?.note("mic restarted, \(self.restarts) so far (engine running: \(self.engine.isRunning))")
            self.begin()
        }
    }

    func stop() {
        on = false
        watchdog?.invalidate()
        link?.micOn = false
        hearing = ""
        round += 1
        pause?.cancel()
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        request?.endAudio()
        task?.cancel()
        request = nil
        task = nil
        try? RobotAudio.configure(mic: false)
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
                if let e = error as NSError?, e.code != 1110 {      // 1110 is just "no speech heard"
                    self.link?.note("speech recognition: \(e.domain) \(e.code)")
                }
                if error != nil || result?.isFinal == true {
                    self.round += 1
                    if !self.hearing.isEmpty, self.link?.speaking != true {      // don't lose what was just said
                        self.pause?.cancel()
                        self.finish(self.hearing)
                        return
                    }
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { self.listen() }
                }
            }
        }
    }

    private func heard(_ text: String) {
        let words = text.lowercased().split { !$0.isLetter && $0 != "'" }.map(String.init)
        // Its own voice comes back through the mic, so ignore a "stop" that it's saying itself.
        let itself = link?.speaking == true && (link?.lastSaid.lowercased().contains("stop") ?? false)
        if !stopSent, !itself, words.contains(where: { ["stop", "halt", "freeze"].contains($0) }) {
            stopSent = true
            link?.sendStop()
        }
        guard link?.speaking != true, text != hearing else { return }
        hearing = text
        lastWords = Date()
        pause?.cancel()
        let work = DispatchWorkItem { [weak self] in self?.finish(text) }
        pause = work
        DispatchQueue.main.asyncAfter(deadline: .now() + (link?.pause ?? 1.1), execute: work)
    }

    /// Notes when the mic hears something clearly louder than the room.
    private func measure(_ buffer: AVAudioPCMBuffer) {
        guard let samples = buffer.floatChannelData?[0], buffer.frameLength > 0 else { return }
        var sum: Float = 0
        for i in 0..<Int(buffer.frameLength) { sum += samples[i] * samples[i] }
        let level = (sum / Float(buffer.frameLength)).squareRoot()
        floor = level < floor ? level : min(floor * 1.005 + 0.000001, 0.05)
        if level > max(0.004, floor * 3) { lastLoud = Date() }
    }

    /// hear: from your last sound to the last words appearing. finish: from then until now, being sure you're done.
    private func ears() -> [String: Double] {
        let now = Date()
        var e = ["finish": now.timeIntervalSince(lastWords)]
        let lag = lastWords.timeIntervalSince(lastLoud)
        if lag > 0, lag < 5 { e["hear"] = lag }
        return e
    }

    private func finish(_ text: String) {
        defer { listen() }
        guard !stopSent else { return }
        let (named, command) = Wake.split(text)
        if named {
            if command.isEmpty { answerUntil = Date().addingTimeInterval(VoiceInput.ANSWER_WINDOW) } else { link?.sendSpeech(command, ears: ears()) }
        } else if link?.waiting != true, !needsName || Date() < answerUntil {    // noise mustn't cancel an answer
            link?.sendSpeech(text, ears: ears())
        }
    }
}
