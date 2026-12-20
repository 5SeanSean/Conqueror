import AVFoundation
import Vision
import SwiftUI
import CoreGraphics

/// Owns the capture session, runs Vision person detection on each frame,
/// and publishes the people it finds. Also handles front/back switching.
final class CameraManager: NSObject, ObservableObject, AVCaptureVideoDataOutputSampleBufferDelegate {

    @Published var people: [PersonArrow] = []
    @Published var isFront: Bool = false

    let session = AVCaptureSession()

    private let videoOutput = AVCaptureVideoDataOutput()
    private let sessionQueue = DispatchQueue(label: "camera.session")
    private let visionQueue  = DispatchQueue(label: "vision.work")
    private var currentInput: AVCaptureDeviceInput?
    private var useFront = false
    private var configured = false

    private lazy var request: VNDetectHumanRectanglesRequest = {
        let r = VNDetectHumanRectanglesRequest()
        if #available(iOS 15.0, *) { r.upperBodyOnly = false } // full-body boxes
        return r
    }()

    // MARK: lifecycle

    func start() {
        AVCaptureDevice.requestAccess(for: .video) { granted in
            guard granted else { return }
            self.sessionQueue.async {
                self.configureIfNeeded()
                if !self.session.isRunning { self.session.startRunning() }
            }
        }
    }

    func stop() {
        sessionQueue.async {
            if self.session.isRunning { self.session.stopRunning() }
        }
    }

    func switchCamera() {
        sessionQueue.async {
            self.useFront.toggle()
            self.session.beginConfiguration()
            self.addInput(front: self.useFront)
            self.session.commitConfiguration()
            let f = self.useFront
            DispatchQueue.main.async { self.isFront = f }
        }
    }

    // MARK: configuration

    private func configureIfNeeded() {
        guard !configured else { return }
        session.beginConfiguration()
        session.sessionPreset = .high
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
        guard let device = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: pos)
                        ?? AVCaptureDevice.default(for: .video),
              let input = try? AVCaptureDeviceInput(device: device),
              session.canAddInput(input) else { return }
        session.addInput(input)
        currentInput = input
    }

    // MARK: per-frame detection

    func captureOutput(_ output: AVCaptureOutput,
                       didOutput sampleBuffer: CMSampleBuffer,
                       from connection: AVCaptureConnection) {
        guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }

        // Orient the frame to portrait-up for Vision. If your overlay looks
        // rotated/mirrored, these two values are the first thing to tweak.
        let orientation: CGImagePropertyOrientation = useFront ? .leftMirrored : .right

        let handler = VNImageRequestHandler(cvPixelBuffer: pixelBuffer,
                                            orientation: orientation,
                                            options: [:])
        do {
            try handler.perform([request])
            let results = (request.results as? [VNDetectedObjectObservation]) ?? []
            let arrows: [PersonArrow] = results.map { obs in
                let bb = obs.boundingBox                 // normalized, origin BOTTOM-left
                return PersonArrow(centerX: bb.midX,
                                   centerY: 1.0 - bb.midY, // flip to TOP-left origin
                                   boxHeight: bb.height,
                                   confidence: obs.confidence)
            }
            DispatchQueue.main.async { self.people = arrows }
        } catch {
            // Detection failure on a frame is non-fatal; ignore and keep going.
        }
    }
}
