import AVFoundation
import CoreImage
import ImageIO
import SwiftUI
import UIKit

/// One person or object as sent to the Jetson: 0..1 of the upright, unmirrored picture, top-left origin.
struct LinkPerson {
    var id: Int
    var cx: Double
    var cy: Double
    var w: Double
    var h: Double
    var held: Bool
    var label: String

    var json: [String: Any] { ["id": id, "cx": cx, "cy": cy, "w": w, "h": h, "held": held, "label": label] }
}

/// 1 = the normal lens, 0.5 = ultra-wide.
struct Zoom {
    var x: Double
    var min: Double
    var max: Double
}

/// The connection to the robot app on the Jetson. Everything here runs on the main thread
/// except JPEG encoding.
final class RobotLink: NSObject, ObservableObject, URLSessionWebSocketDelegate, AVSpeechSynthesizerDelegate {

    enum Status: Equatable { case off, connecting, connected, failed(String) }

    @Published var status: Status = .off
    @Published var lastSaid = ""
    @Published private(set) var lastAsked = ""        // exactly what was sent
    @Published private(set) var waiting = false      // sent something, no answer yet
    /// True while the mic is running, so speaking doesn't switch it off.
    var micOn = false
    static let DEFAULT_HOST = "10.0.0.76"
    @Published var host = RobotLink.savedHost
    @Published var token = UserDefaults.standard.string(forKey: "robotToken") ?? ""
    @Published private(set) var speaking = false
    @Published private(set) var byCable = false
    /// Muted: replies are only shown, not spoken.
    @Published private(set) var muted = UserDefaults.standard.bool(forKey: "robotMuted")

    /// Called when the robot says something, so the mic can listen for an answer.
    var onSay: (() -> Void)?
    /// Called when the hub asks for the other camera.
    var onFlip: (() -> Void)?
    /// Called when the hub asks for a zoom. 1 = the normal lens.
    var onZoom: ((Double) -> Void)?
    /// Called when the hub turns the mic on or off.
    var onMic: ((Bool) -> Void)?

    /// Seconds of silence that end a sentence. The robot can change it when we connect.
    private(set) var pause = 1.1
    /// Replies waiting to be spoken: their number, and when they arrived. For the robot's timing log.
    private var arrivals: [ObjectIdentifier: (id: Int, at: Date)] = [:]
    private var moreComing = false      // the robot is still working on the rest of this reply

    static let PEOPLE_HZ = 15.0
    static let VIDEO_HZ = 10.0
    static let VIDEO_LONG_SIDE: CGFloat = 640

    private let cable = CableServer()
    private var session: URLSession!
    private var socket: URLSessionWebSocketTask?
    private var wanted = false
    private var asked = 0
    private var toSay = 0               // replies queued or being spoken
    private var quiet: Timer?
    private var videoOn = false
    private var frameRequests: [Int] = []
    private var encoding = false
    private var videoInFlight = false
    private var lastPeople = Date.distantPast
    private var lastVideo = Date.distantPast
    private var lastShapes = Date.distantPast
    private var shaping = false
    private let shapeQueue = DispatchQueue(label: "link.shapes", qos: .utility)
    private let encodeQueue = DispatchQueue(label: "link.encode", qos: .userInitiated)
    private let ci = CIContext()
    private let voice = AVSpeechSynthesizer()

    override init() {
        super.init()
        session = URLSession(configuration: .default, delegate: self, delegateQueue: .main)
        voice.delegate = self
        cable.onOpen = { [weak self] in
            guard let self = self else { return }
            self.drop()                         // the cable replaces Wi-Fi
            self.byCable = true
            self.status = .connecting
        }
        cable.onText = { [weak self] text in self?.handle(text) }
        cable.onClose = { [weak self] in
            guard let self = self, self.byCable else { return }
            self.byCable = false
            self.drop()
            self.status = .off
            if self.wanted { self.open() }
        }
    }

    /// Also called when the app comes back to the front, because iOS closes listeners in the background.
    func listenForCable() { if !byCable { cable.start() } }

    private static var savedHost: String {
        let h = UserDefaults.standard.string(forKey: "robotHost") ?? ""
        return h.isEmpty ? DEFAULT_HOST : h
    }

    var isConnected: Bool { status == .connected }

    // MARK: - Connecting

    func connect() {
        host = host.trimmingCharacters(in: .whitespacesAndNewlines)
        token = token.trimmingCharacters(in: .whitespacesAndNewlines)
        if host.isEmpty { host = RobotLink.DEFAULT_HOST }
        UserDefaults.standard.set(host, forKey: "robotHost")
        UserDefaults.standard.set(token, forKey: "robotToken")
        guard !token.isEmpty else { status = .failed("Enter the token"); return }
        wanted = true
        if !byCable { open() }
    }

    func disconnect() {
        wanted = false
        cable.stop()
        byCable = false
        drop()
        status = .off
    }

    private func drop() {
        socket?.cancel(with: .goingAway, reason: nil)
        socket = nil
        videoOn = false
        moreComing = false
        videoInFlight = false
        waiting = false
        frameRequests = []
        UIApplication.shared.isIdleTimerDisabled = false
    }

    private func open() {
        guard !byCable else { return }
        drop()
        let address = host.contains(":") ? host : host + ":8765"
        guard let url = URL(string: "ws://" + address + "/phone") else { status = .failed("Bad address"); return }
        status = .connecting
        let s = session.webSocketTask(with: url)
        socket = s
        s.resume()
        send(["token": token])
        receive(s)
    }

    private func retry(_ why: String) {
        drop()
        status = .failed(why)
        guard wanted else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in
            guard let self = self, self.wanted, self.socket == nil else { return }
            self.open()
        }
    }

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask,
                    didCloseWith closeCode: URLSessionWebSocketTask.CloseCode, reason: Data?) {
        guard webSocketTask === socket else { return }
        closed(webSocketTask)
    }

    private func closed(_ s: URLSessionWebSocketTask) {
        switch s.closeCode.rawValue {
        case 4001: wanted = false; retry("Wrong token")
        case 4002: wanted = false; retry("Another phone took over")
        default: retry("Can't reach the robot")
        }
    }

    private func receive(_ s: URLSessionWebSocketTask) {
        s.receive { [weak self] result in
            DispatchQueue.main.async {
                guard let self = self, s === self.socket else { return }
                switch result {
                case .failure: self.closed(s)
                case .success(let message):
                    if case .string(let text) = message { self.handle(text) }
                    self.receive(s)
                }
            }
        }
    }

    private func handle(_ text: String) {
        guard let m = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any] else { return }
        switch m["type"] as? String {
        case "welcome":
            status = .connected
            if let p = m["pause"] as? Double, p >= 0.3, p <= 3 { pause = p }
            UIApplication.shared.isIdleTimerDisabled = true
        case "video": videoOn = m["on"] as? Bool ?? false
        case "request_frame":
            if let id = m["id"] as? Int { frameRequests.append(id) }
        case "flip": onFlip?()
        case "zoom":
            if let x = m["x"] as? Double, x > 0 { onZoom?(x) }
        case "mic":
            if let on = m["on"] as? Bool { onMic?(on) }
        case "mute":
            if let on = m["on"] as? Bool { setMuted(on) }
        case "say":
            if let t = m["text"] as? String { say(t, id: m["id"] as? Int, more: m["more"] as? Bool ?? false) }
        case "ping":
            if let t = m["t"] as? Double { send(["type": "pong", "t": t]) }
        default: break
        }
    }

    // MARK: - Sending

    private func send(_ m: [String: Any]) {
        guard let d = try? JSONSerialization.data(withJSONObject: m) else { return }
        if byCable { cable.send(d, text: true); return }
        guard let s = socket, let text = String(data: d, encoding: .utf8) else { return }
        s.send(.string(text)) { _ in }
    }

    /// ears: how long hearing took, in seconds, for the robot's timing log.
    func sendSpeech(_ text: String, ears: [String: Double] = [:]) {
        guard isConnected else { return }
        waiting = true
        lastAsked = text
        asked += 1
        let mine = asked
        DispatchQueue.main.asyncAfter(deadline: .now() + 20) { [weak self] in
            if self?.asked == mine { self?.waiting = false }
        }
        send(["type": "speech", "text": text, "ears": ears])
    }

    func sendStop() {
        moreComing = false
        voice.stopSpeaking(at: .immediate)
        if isConnected { send(["type": "stop"]) }
    }

    /// Called for every analyzed camera frame, with the boxes found in that frame.
    func frame(_ pixels: CVPixelBuffer, people: [LinkPerson], hfov: Double, front: Bool, zoom: Zoom, down: [Double], age: Double) {
        guard isConnected else { return }
        let now = Date()
        if now.timeIntervalSince(lastPeople) >= 1 / RobotLink.PEOPLE_HZ - 0.01 {
            lastPeople = now
            send(["type": "people", "fov": hfov, "front": front, "mic": micOn, "muted": muted, "zoom": [zoom.x, zoom.min, zoom.max], "down": down, "age": age,
                  "people": people.map { $0.json }])
        }
        if videoOn, !shaping, now.timeIntervalSince(lastShapes) >= ShapeFinder.INTERVAL { findShapes(pixels) }
        let live = people.filter { !$0.held }.map { $0.json }
        guard !encoding else { return }
        if let id = frameRequests.first {
            frameRequests.removeFirst()
            encode(pixels, longSide: 1280, quality: 0.8) { [weak self] jpeg in
                self?.send(["type": "frame", "id": id, "people": live, "jpeg": jpeg.base64EncodedString()])
            }
        } else if videoOn, !videoInFlight, now.timeIntervalSince(lastVideo) >= 1 / RobotLink.VIDEO_HZ - 0.01 {
            lastVideo = now
            videoInFlight = true
            let shown = people.map { $0.json }
            encode(pixels, longSide: RobotLink.VIDEO_LONG_SIDE, quality: 0.5) { [weak self] jpeg in
                self?.sendVideo(jpeg, shown)
            }
        }
    }

    /// Outlines of things in view, for the hub's distance drawing. Only while someone is watching.
    private func findShapes(_ pixels: CVPixelBuffer) {
        shaping = true
        lastShapes = Date()
        shapeQueue.async {
            var img = CIImage(cvPixelBuffer: pixels).oriented(.right)
            let scale = min(1, 640 / max(img.extent.width, img.extent.height))
            img = img.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
            let map = self.ci.createCGImage(img, from: img.extent).flatMap { ShapeFinder.find($0) }
            DispatchQueue.main.async {
                self.shaping = false
                guard self.isConnected, let m = map else { return }
                self.send(["type": "shapes", "w": m.w, "h": m.h, "map": m.labels.base64EncodedString()])
            }
        }
    }

    private func encode(_ pixels: CVPixelBuffer, longSide: CGFloat, quality: CGFloat, done: @escaping (Data) -> Void) {
        encoding = true
        encodeQueue.async {
            // .right turns the sensor's landscape picture upright without mirroring, for both cameras.
            var img = CIImage(cvPixelBuffer: pixels).oriented(.right)
            let scale = min(1, longSide / max(img.extent.width, img.extent.height))
            img = img.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
            let key = CIImageRepresentationOption(rawValue: kCGImageDestinationLossyCompressionQuality as String)
            let jpeg = self.ci.jpegRepresentation(of: img, colorSpace: CGColorSpaceCreateDeviceRGB(), options: [key: quality])
            DispatchQueue.main.async {
                self.encoding = false
                if let j = jpeg { done(j) } else { self.videoInFlight = false }
            }
        }
    }

    /// 4-byte big-endian length, JSON with this picture's boxes, then the JPEG.
    private func sendVideo(_ jpeg: Data, _ people: [[String: Any]]) {
        guard let head = try? JSONSerialization.data(withJSONObject: ["people": people]) else {
            videoInFlight = false
            return
        }
        var length = UInt32(head.count).bigEndian
        var packet = Data(bytes: &length, count: 4)
        packet.append(head)
        packet.append(jpeg)
        if byCable {
            cable.send(packet, text: false) { [weak self] in self?.videoInFlight = false }
            return
        }
        guard let s = socket else { videoInFlight = false; return }
        s.send(.data(packet)) { [weak self] _ in
            DispatchQueue.main.async { if s === self?.socket { self?.videoInFlight = false } }
        }
    }

    // MARK: - Speaking

    func setMuted(_ on: Bool) {
        muted = on
        UserDefaults.standard.set(on, forKey: "robotMuted")
        if on { voice.stopSpeaking(at: .immediate) }
    }

    private func say(_ text: String, id: Int?, more: Bool) {
        moreComing = more
        waiting = false
        if text.isEmpty {                       // only says that the reply is complete
            if toSay == 0 { doneSpeaking() }
            return
        }
        lastSaid = text
        if muted { onSay?(); return }
        speaking = true
        if !micOn { try? RobotAudio.configure(mic: false) }
        toSay += 1
        let utterance = AVSpeechUtterance(string: text)
        if let id = id { arrivals[ObjectIdentifier(utterance)] = (id, Date()) }
        voice.speak(utterance)
        // Safety net: if iOS never reports the end, notice that it has gone quiet.
        var silent = 0
        quiet?.invalidate()
        quiet = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] t in
            guard let self = self, self.speaking else { t.invalidate(); return }
            silent = self.voice.isSpeaking ? 0 : silent + 1
            if silent >= (self.moreComing ? 20 : 3) {
                self.note("speech ended without a report")
                self.toSay = 0
                self.moreComing = false
                self.arrivals = [:]
                self.doneSpeaking()
            }
        }
    }

    /// A line for the Jetson's log, so problems on the phone can be seen there.
    func note(_ text: String) { if isConnected { send(["type": "log", "text": text]) } }

    func speechSynthesizer(_ s: AVSpeechSynthesizer, didStart utterance: AVSpeechUtterance) {
        let started = Date(), key = ObjectIdentifier(utterance)
        DispatchQueue.main.async {
            guard let a = self.arrivals.removeValue(forKey: key), self.isConnected else { return }
            self.send(["type": "spoke", "id": a.id, "after": started.timeIntervalSince(a.at)])
        }
    }
    func speechSynthesizer(_ s: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) { finished() }
    func speechSynthesizer(_ s: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) { finished() }

    /// Counts replies instead of asking the synthesizer, which can still say "speaking" at this moment.
    private func finished() {
        DispatchQueue.main.async {
            self.toSay = max(0, self.toSay - 1)
            if self.toSay == 0, !self.moreComing { self.doneSpeaking() }
        }
    }

    private func doneSpeaking() {
        guard speaking else { return }
        speaking = false
        quiet?.invalidate()
        onSay?()
    }
}
