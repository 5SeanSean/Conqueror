import CoreVideo
import Foundation
import Vision

/// A small picture of which pixels belong to which thing: 0 is background, 1, 2, 3... are separate objects.
struct ShapeMap {
    let w: Int
    let h: Int
    let labels: Data
}

/// Outlines whatever stands out in a picture, of any kind. Needs iOS 17; nil on older phones or on failure.
enum ShapeFinder {
    static let INTERVAL = 0.5       // seconds between runs
    static let W = 90, H = 160

    static func find(_ image: CGImage) -> ShapeMap? {
        guard #available(iOS 17.0, macOS 14.0, *) else { return nil }
        let request = VNGenerateForegroundInstanceMaskRequest()
        do { try VNImageRequestHandler(cgImage: image, options: [:]).perform([request]) } catch { return nil }
        guard let mask = request.results?.first?.instanceMask else {
            return ShapeMap(w: W, h: H, labels: Data(count: W * H))         // looked, found nothing
        }
        guard CVPixelBufferGetPixelFormatType(mask) == kCVPixelFormatType_OneComponent8 else { return nil }
        CVPixelBufferLockBaseAddress(mask, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(mask, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(mask) else { return nil }
        let pixels = base.assumingMemoryBound(to: UInt8.self)
        let mw = CVPixelBufferGetWidth(mask), mh = CVPixelBufferGetHeight(mask)
        let row = CVPixelBufferGetBytesPerRow(mask)
        var out = Data(count: W * H)
        for y in 0..<H {
            for x in 0..<W {
                out[y * W + x] = pixels[((2 * y + 1) * mh / (2 * H)) * row + (2 * x + 1) * mw / (2 * W)]
            }
        }
        return ShapeMap(w: W, h: H, labels: out)
    }
}
