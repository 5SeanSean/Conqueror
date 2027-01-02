import AVFoundation
import Vision
import CoreMotion
import ImageIO
import SwiftUI
import simd

enum TorchSetting: String { case auto = "AUTO", on = "ON", off = "OFF" }

enum BoxKind { case body, head, object }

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
    var label: String = ""     // what an object is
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
    /// Actual camera FOV across the image's long side, after zoom.
    @Published var fovLongDeg: Double = 65
    /// Range the FOV slider can reach on the current camera (max = widest lens, min = max zoom).
    @Published var fovMinDeg: Double = 20
    @Published var fovMaxDeg: Double = 65
    /// Chosen FOV in degrees for the active camera (sets the real zoom). 0 = default 1x lens.
    /// The back camera starts at its widest every time the app opens; the front one starts at 1x.
    @Published private(set) var fovUserDeg: Double = CameraManager.WIDEST
    private var fovOther: Double = 0            // the same for the camera not in use
    static let WIDEST: Double = 179             // wider than any lens, so it lands on the widest there is
    /// Zoom as people say it: 1 = the normal lens, 0.5 = ultra-wide.
    @Published private(set) var zoom = Zoom(x: 1, min: 1, max: 1)
    /// Front-camera "flash": 0 = off, else 0..1 strength of the white screen light.
    @Published var screenLight: Double = 0
    var fovDeg: Double { fovLongDeg }

    /// Set the real camera FOV (degrees, long side) by zooming. 0 = default 1x lens.
    func setFov(_ deg: Double) {
        fovUserDeg = deg
        sessionQueue.async { self.applyZoom(deg) }
    }

    /// Zoom by factor, from the hub. 0.5 = ultra-wide.
    func setZoom(_ x: Double) {
        sessionQueue.async {
            guard let l = self.lens() else { return }
            let z = max(l.minZ, min(l.maxZ, x * l.oneX))
            let deg = 2 * atan(l.tanB / z) * 180 / .pi
            self.applyZoom(deg)
            DispatchQueue.main.async { self.fovUserDeg = deg }
        }
    }

    // Tracking
    static let SMOOTHING: CGFloat = 0.30
    static let HOLD_SECONDS: Double = 1.2
    static let HEAD_HOLD_SECONDS: Double = 0.3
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
    // Zoom / FOV
    static let MAX_ZOOM: Double = 8.0
    static let FOV_SCALE: Double = 1.0           // calibrate if grid scale is off at every zoom

    /// Receives every analyzed frame plus its body boxes, for the robot.
    weak var link: RobotLink?

    let session = AVCaptureSession()
    private let videoOutput = AVCaptureVideoDataOutput()
    private let sessionQueue = DispatchQueue(label: "cam.session")
    private let visionQueue = DispatchQueue(label: "cam.vision")
    private var currentInput: AVCaptureDeviceInput?
    private var useFront = false
    private var configured = false

    private let motion = CMMotionManager()
    private var transposeR: Bool? = nil
    private var gravity = SIMD3<Double>(0, -1, 0)      // which way is down, in the phone's own axes

    private var smoothB: Double = 0
    private var haveB = false
    private var torchOn = false
    private var lastTorchUpdate = Date.distantPast
    private var lastKnownB: Double = 0
    private var screenOn = false
    /// The LED, only while the back camera is the active input.
    private var torchDevice: AVCaptureDevice? {
        guard !useFront, let d = currentInput?.device, d.hasTorch else { return nil }
        return d
    }

    private final class Track {
        private static var count = 0
        let id = UUID()
        let num: Int                 // short ID for the robot
        let label: String
        var raw: CGRect              // latest detection, before smoothing
        let kind: BoxKind
        var cx: CGFloat; var cy: CGFloat; var w: CGFloat; var h: CGFloat
        var lastSeen: Date
        var worldDir: SIMD3<Double>?
        init(_ kind: BoxKind, _ r: CGRect, label: String = "") {
            self.label = label
            self.kind = kind
            Track.count += 1
            num = Track.count
            raw = r
            cx = r.midX; cy = r.midY; w = r.width; h = r.height
            lastSeen = Date()
        }
        var rect: CGRect { CGRect(x: cx - w / 2, y: cy - h / 2, width: w, height: h) }
        func isHeld(_ now: Date) -> Bool { now.timeIntervalSince(lastSeen) > (kind == .object ? 0.4 : 0.2) }
    }
    private var tracks: [Track] = []

    private lazy var bodyRequest: VNDetectHumanRectanglesRequest = {
        let r = VNDetectHumanRectanglesRequest()
        r.upperBodyOnly = false
        return r
    }()
    private let faceRequest = VNDetectFaceRectanglesRequest()
    private lazy var objectFinder = ObjectFinder()
    private var lastObjectRun = Date.distantPast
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
        let fov = fovOther                 // each camera keeps its own zoom
        fovOther = fovUserDeg
        fovUserDeg = fov
        sessionQueue.async {
            self.setTorch(on: false, level: 1)
            self.useFront.toggle()
            self.session.beginConfiguration()
            self.addInput(front: self.useFront)
            self.session.commitConfiguration()
            self.applyZoom(fov)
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
            self.gravity = g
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
        applyZoom(CameraManager.WIDEST)
    }

    private func addInput(front: Bool) {
        if let ci = currentInput { session.removeInput(ci) }
        // Back: the dual-wide virtual camera can zoom out to the 0.5x ultra-wide
        // and switches lenses automatically. Front: the single wide camera.
        var dev: AVCaptureDevice? = nil
        if !front { dev = AVCaptureDevice.default(.builtInDualWideCamera, for: .video, position: .back) }
        if dev == nil { dev = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: front ? .front : .back) }
        guard let d = dev ?? AVCaptureDevice.default(for: .video),
              let input = try? AVCaptureDeviceInput(device: d), session.canAddInput(input) else { return }
        session.addInput(input)
        currentInput = input
    }

    /// The active camera's 1.0 zoom field of view (as a tangent), its zoom range, and which factor is "1x".
    private func lens() -> (tanB: Double, minZ: Double, maxZ: Double, oneX: Double)? {
        guard let dev = currentInput?.device else { return nil }
        let base = Double(dev.activeFormat.videoFieldOfView) * CameraManager.FOV_SCALE
        guard base > 10 else { return nil }
        let minZ = Double(dev.minAvailableVideoZoomFactor)
        let maxZ = max(minZ, min(Double(dev.maxAvailableVideoZoomFactor), CameraManager.MAX_ZOOM))
        // Zoom factor where the virtual device switches to the regular wide lens = "1x".
        let oneX = dev.virtualDeviceSwitchOverVideoZoomFactors.first?.doubleValue ?? 1.0
        return (tan(base * .pi / 360), minZ, maxZ, oneX)
    }

    /// Zoom the active camera so its long-side FOV is `deg` (0 = default 1x lens),
    /// then publish the real FOV and the reachable range. Runs on sessionQueue.
    private func applyZoom(_ deg: Double) {
        guard let dev = currentInput?.device, let l = lens() else { return }
        let (tanB, minZ, maxZ, oneX) = l
        var z = deg > 0 ? tanB / tan(deg * .pi / 360) : oneX
        z = max(minZ, min(maxZ, z))
        do {
            try dev.lockForConfiguration()
            dev.videoZoomFactor = CGFloat(z)
            dev.unlockForConfiguration()
        } catch { }
        func fovAt(_ zz: Double) -> Double { 2 * atan(tanB / zz) * 180 / .pi }
        let now = fovAt(z), wide = fovAt(minZ), narrow = fovAt(maxZ)
        DispatchQueue.main.async {
            self.fovLongDeg = now
            self.fovMaxDeg = wide
            self.fovMinDeg = narrow
            self.zoom = Zoom(x: z / oneX, min: minZ / oneX, max: maxZ / oneX)
        }
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        guard let pb = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let w = CVPixelBufferGetWidth(pb), h = CVPixelBufferGetHeight(pb)
        let aspect = CGFloat(min(w, h)) / CGFloat(max(w, h))
        let front = useFront
        let orientation: CGImagePropertyOrientation = front ? .leftMirrored : .right
        let handler = VNImageRequestHandler(cvPixelBuffer: pb, orientation: orientation, options: [:])
        var bodies: [CGRect] = []
        var heads: [CGRect] = []
        var objects: [FoundObject]? = nil      // nil = not looked for in this frame
        if let finder = objectFinder, Date().timeIntervalSince(lastObjectRun) >= ObjectFinder.INTERVAL {
            lastObjectRun = Date()
            if (try? handler.perform([finder.request])) != nil { objects = finder.results }
        }
        do {
            try handler.perform([bodyRequest, faceRequest, poseRequest])
            bodies = (bodyRequest.results ?? []).map { Self.topLeft($0.boundingBox) }
            let faceHeads = Self.faceHeads(faceRequest.results ?? [])
            let poseHeads = Self.poseHeads(poseRequest.results ?? [], aspect: aspect)
            heads = Self.assignHeads(bodies: bodies, faces: faceHeads, poses: poseHeads)
        } catch { }
        if let b = Self.readBrightness(sampleBuffer) { onBrightness(b) }
        let taken = CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(sampleBuffer))
        DispatchQueue.main.async {
            self.imageAspect = aspect
            self.updateTracks(bodies: bodies, heads: heads, objects: objects)
            self.link?.frame(pb, people: self.linkPeople(mirrored: front), hfov: self.shortFovDeg, front: front, zoom: self.zoom,
                             down: self.downInPicture(front: front),
                             age: CMTimeGetSeconds(CMClockGetTime(CMClockGetHostTimeClock())) - taken)
        }
    }

    /// Which way is down, as seen in the unmirrored picture: right, down, and away from the camera.
    private func downInPicture(front: Bool) -> [Double] {
        front ? [-gravity.x, -gravity.y, gravity.z] : [gravity.x, -gravity.y, -gravity.z]
    }

    /// Horizontal field of view of the upright picture.
    private var shortFovDeg: Double {
        2 * atan(tan(fovDeg * .pi / 360) * Double(imageAspect)) * 180 / .pi
    }

    /// People and objects for the robot, always unmirrored. Live boxes use the raw detection so they match the picture.
    private func linkPeople(mirrored: Bool) -> [LinkPerson] {
        let now = Date()
        return tracks.filter { $0.kind != .head }.map { t in
            let held = t.isHeld(now)
            let r = held ? t.rect : t.raw
            return LinkPerson(id: t.num, cx: Double(mirrored ? 1 - r.midX : r.midX), cy: Double(r.midY),
                              w: Double(r.width), h: Double(r.height), held: held,
                              label: t.kind == .object ? t.label : "person")
        }
    }

    /// Vision bottom-left-origin rect -> top-left-origin rect.
    private static func topLeft(_ r: CGRect) -> CGRect {
        CGRect(x: r.minX, y: 1 - r.maxY, width: r.width, height: r.height)
    }

    /// Face rectangles expanded to cover the whole head.
    private static func faceHeads(_ faces: [VNFaceObservation]) -> [CGRect] {
        faces.map { f in
            let r = topLeft(f.boundingBox)
            let hh = r.height * 1.5
            let hw = r.width * 1.25
            return CGRect(x: r.midX - hw / 2, y: r.midY - r.height * 0.15 - hh / 2, width: hw, height: hh)
        }
    }

    /// One head per body: the face (preferred) or pose head nearest the top-center
    /// of each body. Faces with no body are kept only if they don't overlap a kept head.
    /// Pose heads with no body are dropped.
    private static func assignHeads(bodies: [CGRect], faces: [CGRect], poses: [CGRect]) -> [CGRect] {
        var out: [CGRect] = []
        var usedF = Set<Int>(), usedP = Set<Int>()
        func overlapsKept(_ r: CGRect) -> Bool {
            let c = CGPoint(x: r.midX, y: r.midY)
            return out.contains { $0.contains(c) || iou($0, r) > 0.1 }
        }
        func best(_ cands: [CGRect], _ used: Set<Int>, _ b: CGRect) -> Int? {
            let zone = CGRect(x: b.minX - b.width * 0.1, y: b.minY - b.height * 0.1,
                              width: b.width * 1.2, height: b.height * 0.6)
            let target = CGPoint(x: b.midX, y: b.minY + b.height * 0.12)
            var bi: Int? = nil
            var bd = CGFloat.greatestFiniteMagnitude
            for (i, r) in cands.enumerated() where !used.contains(i) {
                let c = CGPoint(x: r.midX, y: r.midY)
                guard zone.contains(c), !overlapsKept(r) else { continue }
                let d = hypot(c.x - target.x, c.y - target.y)
                if d < bd { bd = d; bi = i }
            }
            return bi
        }
        // Smaller bodies first so a person nested inside a bigger box keeps their own head.
        for b in bodies.sorted(by: { $0.width * $0.height < $1.width * $1.height }) {
            if let i = best(faces, usedF, b) { usedF.insert(i); out.append(faces[i]) }
            else if let i = best(poses, usedP, b) { usedP.insert(i); out.append(poses[i]) }
        }
        for (i, f) in faces.enumerated() where !usedF.contains(i) && !overlapsKept(f) {
            out.append(f)
        }
        return out
    }

    /// Heads estimated from body-pose keypoints (works for side/back views).
    private static func poseHeads(_ poses: [VNHumanBodyPoseObservation], aspect: CGFloat) -> [CGRect] {
        var out: [CGRect] = []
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
            out.append(r)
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

    private func updateTracks(bodies: [CGRect], heads: [CGRect], objects: [FoundObject]?) {
        let now = Date()
        let m = model
        match(.body, bodies, now, m)
        match(.head, heads, now, m)
        if let found = objects {
            let gone = tracks.filter { $0.kind == .object }.map { $0.label }
            for label in Set(found.map { $0.label } + gone) {
                match(.object, found.filter { $0.label == label }.map { $0.rect }, now, m, label: label)
            }
        }

        // A held (interpolated) box that overlaps a live box of the same kind is a
        // duplicate of a re-found person: drop it.
        let live = tracks.filter { !$0.isHeld(now) }
        tracks.removeAll { t in
            guard t.isHeld(now) else { return false }
            return live.contains { l in
                l.kind == t.kind && l.label == t.label && (Self.iou(l.rect, t.rect) > CameraManager.DEDUPE_IOU
                                     || l.rect.contains(CGPoint(x: t.cx, y: t.cy)))
            }
        }
        tracks.removeAll {
            let hold = $0.kind == .head ? CameraManager.HEAD_HOLD_SECONDS : CameraManager.HOLD_SECONDS
            return now.timeIntervalSince($0.lastSeen) > hold
        }
        publish()
    }

    /// Globally greedy nearest-first matching of detections to existing tracks.
    private func match(_ kind: BoxKind, _ raws: [CGRect], _ now: Date, _ m: CameraModel, label: String = "") {
        let ts = tracks.filter { $0.kind == kind && $0.label == label }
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
            t.raw = r
            t.lastSeen = now
            t.worldDir = m.world(u: Double(t.cx), v: Double(t.cy))
        }
        for (ri, r) in raws.enumerated() where !usedR.contains(ri) {
            let t = Track(kind, r, label: label)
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
            case .object:
                dist = 0
            }
            return PersonBox(id: t.id, kind: t.kind, cx: t.cx, cy: t.cy, w: t.w, h: t.h,
                             distance: dist, posture: posture, held: t.isHeld(now), label: t.label)
        }
    }
}
