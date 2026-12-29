import CoreML
import Vision

/// One object found in a frame. The rect is 0..1 with a top-left origin, like the other boxes.
struct FoundObject {
    let label: String
    let rect: CGRect
}

/// Finds 79 kinds of everyday objects with a small YOLO model. People are left to the body detector.
final class ObjectFinder {
    static let MIN_CONFIDENCE: Float = 0.45
    static let INTERVAL = 0.1       // seconds between runs
    static let MAX_OBJECTS = 20

    let request: VNCoreMLRequest

    init?(modelAt url: URL? = Bundle.main.url(forResource: "ObjectDetector", withExtension: "mlmodelc")) {
        guard let url = url, let ml = try? MLModel(contentsOf: url), let model = try? VNCoreMLModel(for: ml) else { return nil }
        request = VNCoreMLRequest(model: model)
        request.imageCropAndScaleOption = .scaleFit
    }

    var results: [FoundObject] {
        let all = (request.results as? [VNRecognizedObjectObservation]) ?? []
        let good = all.compactMap { o -> FoundObject? in
            guard let best = o.labels.first, best.confidence >= ObjectFinder.MIN_CONFIDENCE, best.identifier != "person" else { return nil }
            let b = o.boundingBox
            let r = CGRect(x: b.minX, y: 1 - b.maxY, width: b.width, height: b.height)
                .intersection(CGRect(x: 0, y: 0, width: 1, height: 1))
            return r.isNull || r.isEmpty ? nil : FoundObject(label: best.identifier, rect: r)
        }
        return Array(good.prefix(ObjectFinder.MAX_OBJECTS))
    }
}
