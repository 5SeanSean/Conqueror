import Foundation
import CoreGraphics

/// One detected person, as needed to draw an arrow.
/// Coordinates are normalized 0..1 with a TOP-LEFT origin (matches SwiftUI).
struct PersonArrow: Identifiable {
    let id = UUID()
    let centerX: CGFloat   // horizontal position of the person, 0 (left) .. 1 (right)
    let centerY: CGFloat   // vertical position, 0 (top) .. 1 (bottom)
    let boxHeight: CGFloat // person bounding-box height, 0..1 (bigger = closer)
    let confidence: Float
}
