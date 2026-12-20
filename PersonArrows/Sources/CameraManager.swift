import AVFoundation
import Vision
import CoreMotion
import ImageIO
import SwiftUI
import simd

enum TorchSetting: String { case auto = "AUTO", on = "ON", off = "OFF" }

enum BoxKind { case body, head }

/// One detected box as drawn: normalized 0..1, TOP-LEFT origin, image space (unmirrored).
struct PersonBox: Identifiable, Equatable {
    let id: UUID
    var kind: BoxKind
    var cx: CGFloat
    var cy: CGFloat
    var w: CGFloat
    var h: CGFloat
    var distance: Double
    var posture: String
    var held: Bool
}

/// Pinhole camera model tying normalized image coords to world directions.
/// R maps the CoreMotion reference frame (Z up) into the device frame
/// (portrait: x right, y up, z out of the screen). Back camera looks along -z.
struct CameraModel {
    var R: simd_double3x3
    var f: Double          // focal length in units of image height
    var aspect: Double     // image width / height (portrait, < 1)
    var front: Bool

    /// Normalized image point (top-left origin; front camera = mirrored, as displayed) -> unit world direction.
    func world(u: Double, v: Double) -> SIMD3<Double> {
        let xh = (u - 0.5) * aspect
        let yh = v - 0.5
        let d = front ? SIMD3(xh, -yh, f) : SIMD3(xh, -yh, -f)
        return simd_normalize(R.transpose * d)
    }

    /// World direction -> normalized image point, or nil if behind the camera.
    func image(_ w: SIMD3<Double>) -> CGPoint? {
        let d = R * w
        let depth = front ? d.z : -d.z
        guard depth > 0.05 else { return nil }
        let xh = d.x * f / depth
        let yh = -d.y * f / depth
        return CGPoint(x: xh / aspect + 0.5, y: yh + 0.5)
    }
}

final class CameraManager: NSObject, ObservableObject, AVCaptureVideoDataOutputSampleBufferDelegate {

    @Published var people: [PersonBox] = []
    @Published var isFront = false
    @Published var imageAspect: CGFloat = 9.0 / 16.0
    @Published var attitude = matrix_identity_double3x3   // reference -> device
    @Published var rollDeg: Double = 0
    @Published var brightness: Double = 0
    @Published var torchSetting: TorchSetting = .auto
    @Published var fovLongDeg: Double = 65               // measured FOV across the image's long side
    /// User-set FOV (degrees, long side) used by the grid and world mapping. 0 = use measured.
    @Published var fovUserDeg: Double = UserDefaults.standard.double(forKey: "fovUserDeg") {
        didSet { UserDefaults.standard.set(fovUserDeg, forKey: "fovUserDeg") }
    }
    /// Front-camera "flash": 0 = off, else 0..1 strength of the white screen light.
    @Published var screenLight: Double = 0
    var fovDeg: Double { fovUserDeg > 0 ? fovUserDeg : fovLongDeg }

    // Tracking
    static let SMOOTHING: CGFloat = 0.30
    static let HOLD_SECONDS: Double = 1.2
    static let MATCH_FRAC: CGFloat = 0.6      // match gate = this * box height
    static let HELD_GATE_MULT: CGFloat = 1.5  // held tracks get a wider gate
    static let DEDUPE_IOU: CGFloat = 0.2      // held box overlapping a live one is dropped
    // Distance
    static let DISTANCE_K: Double = 1.5
    static let HEAD_HEIGHT_M: Double = 0.23
    // Torch
    static let ON_BELOW: Double = 0.0
    static let OFF_ABOVE: Double = 2.0
    static let LEVEL_THRESH: Double = 1.0
    static let LEVEL_RANGE: Double = 4.0
    static let MIN_LEVEL: Float = 0.1
    static let SCREEN_MIN_LEVEL: Double = 0.6   // weakest front screen light when on

    let session = AVCaptureSession()
    private let videoOutput = AVCaptureVideoDataOutput()
    private let sessionQueue = DispatchQueue(label: "cam.session")
    private let visionQueue = DispatchQueue(label: "cam.vision")
    private var currentInput: AVCaptureDeviceInput?
    private var useFront = false
    private var configured = false

    private let motion = CMMotionManager()
    private var transposeR: Bool? = nil

    private var smoothB: Double = 0
    private var haveB = false
    private var torchOn = false
    private var lastTorchUpdate = Date.distantPast
    private var lastKnownB: Double = 0
    private var screenOn = false
    /// The back camera owns the LED (only used while the back camera is active).
    private lazy var torchDevice: AVCaptureDevice? =
        AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back)

    private final class Track {
        let id = UUID()
        let kind: BoxKind
        var cx: CGFloat; var cy: CGFloat; var w: CGFloat; var h: CGFloat
        var lastSeen: Date
        var worldDir: SIMD3<Double>?
        init(_ kind: BoxKind, _ r: CGRect) {
            self.kind = kind
            cx = r.midX; cy = r.midY; w = r.width; h = r.height
            lastSeen = Date()
        }
        var rect: CGRect { CGRect(x: cx - w / 2, y: cy - h / 2, width: w, height: h) }
        func isHeld(_ now: Date) -> Bool { now.timeIntervalSince(lastSeen) > 0.2 }
    }
    private var tracks: [Track] = []

    private lazy var bodyRequest: VNDetectHumanRectanglesRequest = {
        let r = VNDetectHumanRectanglesRequest()
        r.upperBodyOnly = false
        return r
    }()
    private let faceRequest = VNDetectFaceRectanglesRequest()
    private let poseRequest = VNDetectHumanBodyPoseRequest()

    var model: CameraModel {
        CameraModel(R: attitude,
                    f: 0.5 / tan(fovDeg * .pi / 360),
                    aspect: Double(imageAspect),
                    front: isFront)
    }

    func start() {
        AVCaptureDevice.requestAccess(for: .video) { ok in
            guard ok else { return }
            self.sessionQueue.async {
                self.configureIfNeeded()
                if !self.session.isRunning { self.session.startRunning() }
            }
            DispatchQueue.main.async { self.startMotion() }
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
            self.useFront.toggle()
            self.session.beginConfiguration()
            self.addInput(front: self.useFront)
            self.session.commitConfiguration()
            let f = self.useFront
            self.lastTorchUpdate = .distantPast
            self.applyTorch(self.lastKnownB, setting: self.torchSetting)
            DispatchQueue.main.async { self.isFront = f; self.tracks.removeAll(); self.publish() }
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

    // MARK: - Motion

    private func startMotion() {
        guard motion.isDeviceMotionAvailable, !motion.isDeviceMotionActive else { return }
        motion.deviceMotionUpdateInterval = 1.0 / 60.0
        motion.startDeviceMotionUpdates(using: .xArbitraryZVertical, to: .main) { [weak self] dm, _ in
            guard let self = self, let dm = dm else { return }
            let g = SIMD3(dm.gravity.x, dm.gravity.y, dm.gravity.z)
            self.attitude = self.referenceToDevice(dm.attitude.rotationMatrix, gravity: g)
            self.rollDeg = atan2(g.x, -g.y) * 180 / .pi

            // Held tracks stay pinned to their world direction while the phone moves.
            let now = Date()
            let m = self.model
            var moved = false
            for t in self.tracks where t.isHeld(now) {
                if let w = t.worldDir, let p = m.image(w) {
                    t.cx = p.x; t.cy = p.y
                    moved = true
                }
            }
            if moved { self.publish() }
        }
    }

    /// CoreMotion's matrix convention is easy to get backwards, so pick the
    /// orientation whose predicted gravity matches the measured gravity.
    private func referenceToDevice(_ r: CMRotationMatrix, gravity g: SIMD3<Double>) -> simd_double3x3 {
        let a = simd_double3x3(rows: [SIMD3(r.m11, r.m12, r.m13),
                                      SIMD3(r.m21, r.m22, r.m23),
                                      SIMD3(r.m31, r.m32, r.m33)])
        let down = SIMD3<Double>(0, 0, -1)
        let e1 = simd_length(a * down - g)
        let e2 = simd_length(a.transpose * down - g)
        if abs(e1 - e2) > 0.3 { transposeR = e2 < e1 }
        let useT = transposeR ?? (e2 < e1)
        return useT ? a.transpose : a
    }

    // MARK: - Capture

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
        let fov = Double(dev.activeFormat.videoFieldOfView)
        if fov > 10 { DispatchQueue.main.async { self.fovLongDeg = fov } }
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        guard let pb = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let w = CVPixelBufferGetWidth(pb), h = CVPixelBufferGetHeight(pb)
        let aspect = CGFloat(min(w, h)) / CGFloat(max(w, h))
        let orientation: CGImagePropertyOrientation = useFront ? .leftMirrored : .right
        let handler = VNImageRequestHandler(cvPixelBuffer: pb, orientation: orientation, options: [:])
        var bodies: [CGRect] = []
        var heads: [CGRect] = []
        do {
            try handler.perform([bodyRequest, faceRequest, poseRequest])
            bodies = (bodyRequest.results ?? []).map { Self.topLeft($0.boundingBox) }
            heads = Self.headBoxes(faces: faceRequest.results ?? [],
                                   poses: poseRequest.results ?? [],
                                   aspect: aspect)
        } catch { }
        if let b = Self.readBrightness(sampleBuffer) { onBrightness(b) }
        DispatchQueue.main.async {
            self.imageAspect = aspect
            self.updateTracks(bodies: bodies, heads: heads)
        }
    }

    /// Vision bottom-left-origin rect -> top-left-origin rect.
    private static func topLeft(_ r: CGRect) -> CGRect {
        CGRect(x: r.minX, y: 1 - r.maxY, width: r.width, height: r.height)
    }

    /// Head boxes: expanded face rectangles first, then heads estimated from
    /// body-pose keypoints (works for side/back views) where no face was found.
    private static func headBoxes(faces: [VNFaceObservation], poses: [VNHumanBodyPoseObservation], aspect: CGFloat) -> [CGRect] {
        var out: [CGRect] = []
        for f in faces {
            let r = topLeft(f.boundingBox)
            let hh = r.height * 1.5
            let hw = r.width * 1.25
            out.append(CGRect(x: r.midX - hw / 2, y: r.midY - r.height * 0.15 - hh / 2, width: hw, height: hh))
        }
        for p in poses {
            guard let pts = try? p.recognizedPoints(.all) else { continue }
            func pt(_ j: VNHumanBodyPoseObservation.JointName) -> CGPoint? {
                guard let q = pts[j], q.confidence > 0.3 else { return nil }
                return CGPoint(x: q.location.x, y: 1 - q.location.y)
            }
            // Distance in units of image height (x is scaled by aspect).
            func dist(_ a: CGPoint, _ b: CGPoint) -> CGFloat { hypot((a.x - b.x) * aspect, a.y - b.y) }

            let eyeEar = [pt(.leftEye), pt(.rightEye), pt(.leftEar), pt(.rightEar)].compactMap { $0 }
            let facePts = eyeEar + [pt(.nose)].compactMap { $0 }
            guard facePts.count >= 2 else { continue }
            let anchor = eyeEar.isEmpty ? facePts : eyeEar
            let c = CGPoint(x: anchor.map(\.x).reduce(0, +) / CGFloat(anchor.count),
                            y: anchor.map(\.y).reduce(0, +) / CGFloat(anchor.count))

            var hh: CGFloat = 0
            if let ls = pt(.leftShoulder), let rs = pt(.rightShoulder) { hh = max(hh, dist(ls, rs) * 0.6) }
            if let le = pt(.leftEar), let re = pt(.rightEar) { hh = max(hh, dist(le, re) * 1.6) }
            if let le = pt(.leftEye), let re = pt(.rightEye) { hh = max(hh, dist(le, re) * 3.5) }
            if let n = pt(.nose), let nk = pt(.neck) { hh = max(hh, dist(n, nk) * 1.4) }
            guard hh > 0.01 else { continue }
            let hw = hh * 0.8 / aspect   // back to width-normalized units
            let r = CGRect(x: c.x - hw / 2, y: c.y - hh / 2, width: hw, height: hh)
            if !out.contains(where: { $0.contains(c) }) { out.append(r) }
        }
        return out
    }

    private static func readBrightness(_ sb: CMSampleBuffer) -> Double? {
        guard let md = CMCopyDictionaryOfAttachments(allocator: kCFAllocatorDefault, target: sb, attachmentMode: kCMAttachmentMode_ShouldPropagate) as? [CFString: Any],
              let exif = md[kCGImagePropertyExifDictionary] as? [CFString: Any],
              let b = exif[kCGImagePropertyExifBrightnessValue] as? Double else { return nil }
        return b
    }

    // MARK: - Torch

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
        // The light always points where the active camera looks:
        // back camera -> LED, front camera -> the screen itself.
        let lightOn = useFront ? screenOn : torchOn
        var desiredOn = false
        var level: Float = 1.0
        switch setting {
        case .off: desiredOn = false
        case .on: desiredOn = true; level = 1.0
        case .auto:
            desiredOn = lightOn ? (sb < CameraManager.OFF_ABOVE) : (sb < CameraManager.ON_BELOW)
            if desiredOn {
                let l = (CameraManager.LEVEL_THRESH - sb) / CameraManager.LEVEL_RANGE
                level = Float(max(Double(CameraManager.MIN_LEVEL), min(1.0, l)))
            }
        }
        var screen: Double = 0
        if useFront {
            setTorch(on: false, level: 1)
            screenOn = desiredOn
            if desiredOn { screen = max(CameraManager.SCREEN_MIN_LEVEL, Double(level)) }
        } else {
            screenOn = false
            setTorch(on: desiredOn, level: level)
        }
        DispatchQueue.main.async { if self.screenLight != screen { self.screenLight = screen } }
    }

    private func setTorch(on: Bool, level: Float) {
        guard let dev = torchDevice, dev.hasTorch, dev.isTorchAvailable || !on else { return }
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

    // MARK: - Tracking

    private func updateTracks(bodies: [CGRect], heads: [CGRect]) {
        let now = Date()
        let m = model
        match(.body, bodies, now, m)
        match(.head, heads, now, m)

        // A held (interpolated) box that overlaps a live box of the same kind is a
        // duplicate of a re-found person: drop it.
        let live = tracks.filter { !$0.isHeld(now) }
        tracks.removeAll { t in
            guard t.isHeld(now) else { return false }
            return live.contains { l in
                l.kind == t.kind && (Self.iou(l.rect, t.rect) > CameraManager.DEDUPE_IOU
                                     || l.rect.contains(CGPoint(x: t.cx, y: t.cy)))
            }
        }
        tracks.removeAll { now.timeIntervalSince($0.lastSeen) > CameraManager.HOLD_SECONDS }
        publish()
    }

    /// Globally greedy nearest-first matching of detections to existing tracks.
    private func match(_ kind: BoxKind, _ raws: [CGRect], _ now: Date, _ m: CameraModel) {
        let ts = tracks.filter { $0.kind == kind }
        var pairs: [(d: CGFloat, t: Int, r: Int)] = []
        for (ti, t) in ts.enumerated() {
            for (ri, r) in raws.enumerated() {
                let d = hypot(r.midX - t.cx, r.midY - t.cy)
                var gate = min(0.3, max(0.04, CameraManager.MATCH_FRAC * max(t.h, r.height)))
                if t.isHeld(now) { gate *= CameraManager.HELD_GATE_MULT }
                if d < gate { pairs.append((d, ti, ri)) }
            }
        }
        pairs.sort { $0.d < $1.d }
        var usedT = Set<Int>(), usedR = Set<Int>()
        for p in pairs where !usedT.contains(p.t) && !usedR.contains(p.r) {
            usedT.insert(p.t); usedR.insert(p.r)
            let t = ts[p.t], r = raws[p.r]
            if t.isHeld(now) {
                // Re-found: snap to the real detection, discard the interpolated position.
                t.cx = r.midX; t.cy = r.midY; t.w = r.width; t.h = r.height
            } else {
                let a = CameraManager.SMOOTHING
                t.cx += (r.midX - t.cx) * a
                t.cy += (r.midY - t.cy) * a
                t.w += (r.width - t.w) * a
                t.h += (r.height - t.h) * a
            }
            t.lastSeen = now
            t.worldDir = m.world(u: Double(t.cx), v: Double(t.cy))
        }
        for (ri, r) in raws.enumerated() where !usedR.contains(ri) {
            let t = Track(kind, r)
            t.worldDir = m.world(u: Double(t.cx), v: Double(t.cy))
            tracks.append(t)
        }
    }

    private static func iou(_ a: CGRect, _ b: CGRect) -> CGFloat {
        let i = a.intersection(b)
        guard !i.isNull else { return 0 }
        let ia = i.width * i.height
        let u = a.width * a.height + b.width * b.height - ia
        return u > 0 ? ia / u : 0
    }

    private func publish() {
        let now = Date()
        let f = model.f
        people = tracks.map { t in
            let hf = Double(max(0.02, t.h))
            var dist: Double
            var posture = ""
            switch t.kind {
            case .body:
                dist = CameraManager.DISTANCE_K / hf
                let ratio = t.h / max(0.01, t.w)
                posture = ratio > 1.6 ? "upright" : (ratio > 1.0 ? "partial" : "close")
            case .head:
                dist = CameraManager.HEAD_HEIGHT_M * f / hf
            }
            return PersonBox(id: t.id, kind: t.kind, cx: t.cx, cy: t.cy, w: t.w, h: t.h,
                             distance: dist, posture: posture, held: t.isHeld(now))
        }
    }
}
