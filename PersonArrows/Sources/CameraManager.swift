import AVFoundation
import Vision
import CoreMotion
import ImageIO
import SwiftUI

enum TorchSetting: String { case auto = "AUTO", on = "ON", off = "OFF" }

/// One person as drawn: normalized 0..1, TOP-LEFT origin, image space.
struct PersonBox: Identifiable, Equatable {
    let id: UUID
    var cx: CGFloat
    var cy: CGFloat
    var w: CGFloat
    var h: CGFloat
    var distance: Double
    var posture: String
    var held: Bool
}

final class CameraManager: NSObject, ObservableObject, AVCaptureVideoDataOutputSampleBufferDelegate {

    @Published var people: [PersonBox] = []
    @Published var isFront = false
    @Published var imageAspect: CGFloat = 9.0 / 16.0
    @Published var gx: Double = 0
    @Published var gz: Double = 0
    @Published var rollDeg: Double = 0
    @Published var pitchDeg: Double = 0
    @Published var yawDeg: Double = 0
    @Published var brightness: Double = 0
    @Published var torchSetting: TorchSetting = .auto

    static let SMOOTHING: CGFloat = 0.30
    static let HOLD_SECONDS: Double = 1.2
    static let MATCH_DIST: CGFloat = 0.25
    static let DISTANCE_K: Double = 1.5
    static let GYRO_GAIN: CGFloat = 1.0
    static let GYRO_SIGN_X: CGFloat = 1
    static let GYRO_SIGN_Y: CGFloat = 1
    static let H_FOV: CGFloat = 1.2
    static let V_FOV: CGFloat = 1.0
    static let ON_BELOW: Double = 0.0
    static let OFF_ABOVE: Double = 2.0
    static let LEVEL_THRESH: Double = 1.0
    static let LEVEL_RANGE: Double = 4.0
    static let MIN_LEVEL: Float = 0.1

    let session = AVCaptureSession()
    private let videoOutput = AVCaptureVideoDataOutput()
    private let sessionQueue = DispatchQueue(label: "cam.session")
    private let visionQueue = DispatchQueue(label: "cam.vision")
    private var currentInput: AVCaptureDeviceInput?
    private var useFront = false
    private var configured = false

    private let motion = CMMotionManager()
    private var lastYaw: Double = 0
    private var lastPitch: Double = 0
    private var haveLastAtt = false

    private var smoothB: Double = 0
    private var haveB = false
    private var torchOn = false
    private var lastTorchUpdate = Date.distantPast
    private var lastKnownB: Double = 0

    private final class Track {
        let id = UUID()
        var cx: CGFloat; var cy: CGFloat; var w: CGFloat; var h: CGFloat
        var lastSeen: Date
        init(_ cx: CGFloat, _ cy: CGFloat, _ w: CGFloat, _ h: CGFloat) {
            self.cx = cx; self.cy = cy; self.w = w; self.h = h; self.lastSeen = Date()
        }
    }
    private var tracks: [Track] = []

    private lazy var request: VNDetectHumanRectanglesRequest = {
        let r = VNDetectHumanRectanglesRequest()
        if #available(iOS 15.0, *) { r.upperBodyOnly = false }
        return r
    }()

    func start() {
        AVCaptureDevice.requestAccess(for: .video) { ok in
            guard ok else { return }
            self.sessionQueue.async {
                self.configureIfNeeded()
                if !self.session.isRunning { self.session.startRunning() }
            }
            self.startMotion()
        }
    }

    func stop() {
        sessionQueue.async {
            if self.session.isRunning { self.session.stopRunning() }
            self.setTorch(on: false, level: 1)
        }
        motion.stopDeviceMotionUpdates()
    }

    func switchCamera() {
        sessionQueue.async {
            self.setTorch(on: false, level: 1)
            self.useFront.toggle()
            self.session.beginConfiguration()
            self.addInput(front: self.useFront)
            self.session.commitConfiguration()
            let f = self.useFront
            DispatchQueue.main.async { self.isFront = f; self.tracks.removeAll() }
        }
    }

    func cycleTorch() {
        let next: TorchSetting = torchSetting == .auto ? .on : (torchSetting == .on ? .off : .auto)
        torchSetting = next
        sessionQueue.async {
            self.lastTorchUpdate = .distantPast
            self.applyTorch(self.lastKnownB, setting: next)
        }
    }

    private func startMotion() {
        guard motion.isDeviceMotionAvailable else { return }
        motion.deviceMotionUpdateInterval = 1.0 / 60.0
        motion.startDeviceMotionUpdates(to: .main) { [weak self] dm, _ in
            guard let self = self, let dm = dm else { return }
            let att = dm.attitude
            let deg = 180.0 / Double.pi
            self.gx = dm.gravity.x
            self.gz = dm.gravity.z
            self.rollDeg = att.roll * deg
            self.pitchDeg = att.pitch * deg
            self.yawDeg = att.yaw * deg
            if self.haveLastAtt && CameraManager.GYRO_GAIN > 0 {
                let dYaw = att.yaw - self.lastYaw
                let dPitch = att.pitch - self.lastPitch
                let now = Date()
                var moved = false
                for t in self.tracks where now.timeIntervalSince(t.lastSeen) > 0.05 {
                    t.cx += CameraManager.GYRO_SIGN_X * CGFloat(dYaw) / CameraManager.H_FOV * CameraManager.GYRO_GAIN
                    t.cy += CameraManager.GYRO_SIGN_Y * CGFloat(dPitch) / CameraManager.V_FOV * CameraManager.GYRO_GAIN
                    moved = true
                }
                if moved { self.publish() }
            }
            self.lastYaw = att.yaw; self.lastPitch = att.pitch; self.haveLastAtt = true
        }
    }

    private func configureIfNeeded() {
        guard !configured else { return }
        session.beginConfiguration()
        session.sessionPreset = .hd1280x720
        addInput(front: useFront)
        if session.canAddOutput(videoOutput) {
            videoOutput.alwaysDiscardsLateVideoFrames = true
            videoOutput.setSampleBufferDelegate(self, queue: visionQueue)
            session.addOutput(videoOutput)
        }
        session.commitConfiguration()
        configured = true
    }

    private func addInput(front: Bool) {
        if let ci = currentInput { session.removeInput(ci) }
        let pos: AVCaptureDevice.Position = front ? .front : .back
        guard let dev = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: pos) ?? AVCaptureDevice.default(for: .video),
              let input = try? AVCaptureDeviceInput(device: dev), session.canAddInput(input) else { return }
        session.addInput(input)
        currentInput = input
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        guard let pb = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let w = CVPixelBufferGetWidth(pb), h = CVPixelBufferGetHeight(pb)
        let aspect = CGFloat(min(w, h)) / CGFloat(max(w, h))
        let orientation: CGImagePropertyOrientation = useFront ? .leftMirrored : .right
        let handler = VNImageRequestHandler(cvPixelBuffer: pb, orientation: orientation, options: [:])
        var raws: [CGRect] = []
        do {
            try handler.perform([request])
            let results = (request.results as? [VNDetectedObjectObservation]) ?? []
            for obs in results { raws.append(obs.boundingBox) }
        } catch { }
        if let b = Self.readBrightness(sampleBuffer) { onBrightness(b) }
        DispatchQueue.main.async {
            self.imageAspect = aspect
            self.updateTracks(raws)
        }
    }

    private static func readBrightness(_ sb: CMSampleBuffer) -> Double? {
        guard let md = CMCopyDictionaryOfAttachments(allocator: kCFAllocatorDefault, target: sb, attachmentMode: kCMAttachmentMode_ShouldPropagate) as? [CFString: Any],
              let exif = md[kCGImagePropertyExifDictionary] as? [CFString: Any],
              let b = exif[kCGImagePropertyExifBrightnessValue] as? Double else { return nil }
        return b
    }

    private func onBrightness(_ b: Double) {
        if haveB { smoothB += (b - smoothB) * 0.1 } else { smoothB = b; haveB = true }
        let sb = smoothB
        DispatchQueue.main.async { self.brightness = sb }
        let setting = torchSetting
        sessionQueue.async { self.applyTorch(sb, setting: setting) }
    }

    private func applyTorch(_ sb: Double, setting: TorchSetting) {
        lastKnownB = sb
        guard Date().timeIntervalSince(lastTorchUpdate) > 0.3 else { return }
        lastTorchUpdate = Date()
        guard !useFront, let dev = currentInput?.device, dev.hasTorch, dev.isTorchAvailable else { return }
        var desiredOn = false
        var level: Float = 1.0
        switch setting {
        case .off: desiredOn = false
        case .on: desiredOn = true; level = 1.0
        case .auto:
            desiredOn = torchOn ? (sb < CameraManager.OFF_ABOVE) : (sb < CameraManager.ON_BELOW)
            if desiredOn {
                let l = (CameraManager.LEVEL_THRESH - sb) / CameraManager.LEVEL_RANGE
                level = Float(max(Double(CameraManager.MIN_LEVEL), min(1.0, l)))
            }
        }
        setTorch(on: desiredOn, level: level)
    }

    private func setTorch(on: Bool, level: Float) {
        guard let dev = currentInput?.device, dev.hasTorch else { return }
        do {
            try dev.lockForConfiguration()
            if on {
                if level >= 1.0 { dev.torchMode = .on } else { try? dev.setTorchModeOn(level: level) }
            } else {
                dev.torchMode = .off
            }
            dev.unlockForConfiguration()
            torchOn = on
        } catch { }
    }

    private func updateTracks(_ raws: [CGRect]) {
        var unmatched = Array(raws.indices)
        for t in tracks {
            var best = -1
            var bestD = CameraManager.MATCH_DIST
            for i in unmatched {
                let r = raws[i]
                let d = hypot(r.midX - t.cx, (1 - r.midY) - t.cy)
                if d < bestD { bestD = d; best = i }
            }
            if best >= 0 {
                let r = raws[best]
                let a = CameraManager.SMOOTHING
                t.cx += (r.midX - t.cx) * a
                t.cy += ((1 - r.midY) - t.cy) * a
                t.w += (r.width - t.w) * a
                t.h += (r.height - t.h) * a
                t.lastSeen = Date()
                unmatched.removeAll { $0 == best }
            }
        }
        for i in unmatched {
            let r = raws[i]
            tracks.append(Track(r.midX, 1 - r.midY, r.width, r.height))
        }
        let now = Date()
        tracks.removeAll { now.timeIntervalSince($0.lastSeen) > CameraManager.HOLD_SECONDS }
        publish()
    }

    private func publish() {
        let now = Date()
        people = tracks.map { t in
            let hf = max(0.02, t.h)
            let dist = CameraManager.DISTANCE_K / Double(hf)
            let ratio = t.h / max(0.01, t.w)
            let posture = ratio > 1.6 ? "upright" : (ratio > 1.0 ? "partial" : "close")
            return PersonBox(id: t.id, cx: t.cx, cy: t.cy, w: t.w, h: t.h,
                             distance: dist, posture: posture,
                             held: now.timeIntervalSince(t.lastSeen) > 0.2)
        }
    }
}
