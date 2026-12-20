import SwiftUI

/// Draws one arrow per detected person, from the center of the screen toward
/// that person, scaled by an (approximate) distance.
struct OverlayView: View {

    let people: [PersonArrow]

    /// Set true to INVERT scaling (arrow shrinks as person gets further).
    /// Default false = arrow GROWS as person gets further (as requested).
    static let FLIP_SCALING = false

    var body: some View {
        GeometryReader { geo in
            Canvas { ctx, size in
                let center = CGPoint(x: size.width / 2, y: size.height / 2)
                let maxLen = min(size.width, size.height) * 0.42
                let minLen: CGFloat = 60

                for p in people {
                    let target = CGPoint(x: p.centerX * size.width,
                                         y: p.centerY * size.height)
                    let dx = target.x - center.x
                    let dy = target.y - center.y
                    guard dx != 0 || dy != 0 else { continue }
                    let angle = atan2(dy, dx)

                    // boxHeight: ~0.8 close, ~0.1 far. distanceFactor: 0 close -> 1 far.
                    var distanceFactor = max(0, min(1, 1 - p.boxHeight / 0.9))
                    if OverlayView.FLIP_SCALING { distanceFactor = 1 - distanceFactor }

                    let length = minLen + distanceFactor * (maxLen - minLen)
                    let thickness = 6 + distanceFactor * 12
                    drawArrow(ctx, from: center, angle: angle,
                              length: length, thickness: thickness)
                }
            }
            .ignoresSafeArea()
        }
        .allowsHitTesting(false)
    }

    private func drawArrow(_ ctx: GraphicsContext, from: CGPoint,
                           angle: CGFloat, length: CGFloat, thickness: CGFloat) {
        let end = CGPoint(x: from.x + cos(angle) * length,
                          y: from.y + sin(angle) * length)

        var shaft = Path()
        shaft.move(to: from)
        shaft.addLine(to: end)
        ctx.stroke(shaft, with: .color(.green),
                   style: StrokeStyle(lineWidth: thickness, lineCap: .round))

        let headLen = thickness * 3
        let a1 = angle + .pi * 0.85
        let a2 = angle - .pi * 0.85
        var head = Path()
        head.move(to: end)
        head.addLine(to: CGPoint(x: end.x + cos(a1) * headLen, y: end.y + sin(a1) * headLen))
        head.addLine(to: CGPoint(x: end.x + cos(a2) * headLen, y: end.y + sin(a2) * headLen))
        head.closeSubpath()
        ctx.fill(head, with: .color(.green))
    }
}
