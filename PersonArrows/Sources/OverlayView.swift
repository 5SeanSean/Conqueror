import SwiftUI
import simd

struct OverlayView: View {
    @ObservedObject var cam: CameraManager

    static let GRID_STEP_DEG: Double = 10
    static let GRID_OPACITY: Double = 0.18

    var body: some View {
        GeometryReader { geo in
            let size = geo.size
            ZStack {
                grid(size)
                centerMark(size)
                ForEach(cam.people) { p in
                    boxView(p, Self.viewRect(p, size, cam.imageAspect, cam.isFront))
                }
                VStack {
                    HStack { gyroHUD; Spacer() }
                    Spacer()
                    descriptionPanel
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                .padding(.top, 230)      // below the robot captions
                .padding(.horizontal, 12)
                .padding(.bottom, 200)
            }
            .animation(.easeOut(duration: 0.14), value: cam.people)
        }
        .allowsHitTesting(false)
        .ignoresSafeArea()
    }

    // MARK: - World-locked grid (both axes: heading + elevation, roll-correct)

    private func grid(_ size: CGSize) -> some View {
        let m = cam.model
        let aspect = cam.imageAspect
        let front = cam.isFront
        return Canvas { ctx, sz in
            func toView(_ w: SIMD3<Double>) -> CGPoint? {
                guard let p = m.image(w) else { return nil }
                return Self.imageToView(p, sz, aspect, front)
            }
            func dir(_ elevDeg: Double, _ headDeg: Double) -> SIMD3<Double> {
                let e = elevDeg * .pi / 180, h = headDeg * .pi / 180
                return SIMD3(cos(e) * cos(h), cos(e) * sin(h), sin(e))
            }
            func stroke(_ pts: [SIMD3<Double>], _ color: Color, _ width: CGFloat) {
                var path = Path()
                var penDown = false
                for w in pts {
                    if let p = toView(w), abs(p.x) < sz.width * 4, abs(p.y) < sz.height * 4 {
                        if penDown { path.addLine(to: p) } else { path.move(to: p); penDown = true }
                    } else { penDown = false }
                }
                ctx.stroke(path, with: .color(color), lineWidth: width)
            }
            let step = Self.GRID_STEP_DEG
            let line = Color.white.opacity(Self.GRID_OPACITY)
            // Elevation lines (horizontal-ish)
            for e in stride(from: -80.0, through: 80.0, by: step) {
                let pts = stride(from: 0.0, through: 360.0, by: 3.0).map { dir(e, $0) }
                if e == 0 { stroke(pts, Color.green.opacity(0.55), 1.5) } else { stroke(pts, line, 1) }
            }
            // Heading lines (vertical-ish)
            for h in stride(from: 0.0, to: 360.0, by: step) {
                let pts = stride(from: -85.0, through: 85.0, by: 3.0).map { dir($0, h) }
                stroke(pts, line, 1)
            }
        }
        .frame(width: size.width, height: size.height)
    }

    private func centerMark(_ size: CGSize) -> some View {
        let c = CGPoint(x: size.width / 2, y: size.height / 2)
        return ZStack {
            Rectangle().fill(Color.green.opacity(0.8)).frame(width: 24, height: 1.5)
            Rectangle().fill(Color.green.opacity(0.8)).frame(width: 1.5, height: 24)
        }
        .position(c)
    }

    // MARK: - Boxes

    @ViewBuilder private func boxView(_ p: PersonBox, _ rect: CGRect) -> some View {
        let isHead = p.kind == .head
        let isObject = p.kind == .object
        let c: Color = p.held ? .yellow : (isObject ? .orange : (isHead ? .cyan : .green))
        RoundedRectangle(cornerRadius: isHead ? 6 : 10)
            .stroke(c, lineWidth: isHead ? 2 : 3)
            .frame(width: max(0, rect.width), height: max(0, rect.height))
            .position(x: rect.midX, y: rect.midY)
        if isHead {
            Text("head ~" + String(format: "%.1f", p.distance) + " m")
                .font(.system(size: 9, weight: .bold)).foregroundColor(.black)
                .padding(.horizontal, 4).padding(.vertical, 1)
                .background(c).cornerRadius(4)
                .position(x: rect.midX, y: rect.maxY + 9)
        } else {
            Text(isObject ? p.label : "~" + String(format: "%.1f", p.distance) + " m")
                .font(.caption).bold().foregroundColor(.black)
                .padding(.horizontal, 6).padding(.vertical, 2)
                .background(c).cornerRadius(6)
                .position(x: rect.midX, y: max(14, rect.minY - 12))
        }
    }

    // MARK: - HUD

    private var gyroHUD: some View {
        let fwd = cam.model.world(u: 0.5, v: 0.5)
        let heading = atan2(fwd.y, fwd.x) * 180 / .pi
        let elev = asin(max(-1, min(1, fwd.z))) * 180 / .pi
        let line1: String = String(format: "hdg %.0f  elev %.0f  roll %.0f", heading, elev, cam.rollDeg)
        let line2: String = String(format: "brightness %.1f   torch ", cam.brightness) + cam.torchSetting.rawValue
        return VStack(alignment: .leading, spacing: 2) {
            Text(line1)
            Text(line2)
        }
        .font(.caption2.monospaced()).foregroundColor(.white)
        .padding(8).background(.black.opacity(0.45)).cornerRadius(8)
    }

    private var descriptionPanel: some View {
        let bodies = cam.people.filter { $0.kind == .body }
        let headCount = cam.people.filter { $0.kind == .head }.count
        let personWord: String = bodies.count == 1 ? "person" : "people"
        let headWord: String = headCount == 1 ? "head" : "heads"
        let objects = cam.people.filter { $0.kind == .object }.map { $0.label }.sorted().joined(separator: ", ")
        let title: String = "\(bodies.count) \(personWord), \(headCount) \(headWord)"
        let front = cam.isFront
        return VStack(alignment: .leading, spacing: 3) {
            Text(title)
                .font(.subheadline).bold().foregroundColor(.white)
            ForEach(bodies) { p in
                Text(Self.describe(p, front))
                    .font(.caption).foregroundColor(.white.opacity(0.9))
            }
            if !objects.isEmpty {
                Text(objects).font(.caption).foregroundColor(.orange)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10).background(.black.opacity(0.45)).cornerRadius(10)
    }

    static func describe(_ p: PersonBox, _ isFront: Bool) -> String {
        let pos: String = positionWord(p, isFront)
        let d: String = String(format: "%.1f", p.distance)
        return "- \(pos), ~\(d) m, \(p.posture)"
    }

    static func positionWord(_ p: PersonBox, _ isFront: Bool) -> String {
        let x = p.cx
        // Front-camera coords are already mirrored to match the preview.
        if x < 0.33 { return "left" } else if x > 0.66 { return "right" } else { return "center" }
    }

    // MARK: - Image -> view mapping (aspect fill)

    private static func displayFrame(_ size: CGSize, _ imageAspect: CGFloat) -> (w: CGFloat, h: CGFloat, ox: CGFloat, oy: CGFloat) {
        let viewAspect = size.width / size.height
        if viewAspect > imageAspect {
            let h = size.width / imageAspect
            return (size.width, h, 0, (size.height - h) / 2)
        } else {
            let w = size.height * imageAspect
            return (w, size.height, (size.width - w) / 2, 0)
        }
    }

    static func imageToView(_ p: CGPoint, _ size: CGSize, _ imageAspect: CGFloat, _ isFront: Bool) -> CGPoint {
        let d = displayFrame(size, imageAspect)
        let x = p.x   // front coords already mirrored by .leftMirrored
        return CGPoint(x: d.ox + x * d.w, y: d.oy + p.y * d.h)
    }

    static func viewRect(_ p: PersonBox, _ size: CGSize, _ imageAspect: CGFloat, _ isFront: Bool) -> CGRect {
        let d = displayFrame(size, imageAspect)
        let c = imageToView(CGPoint(x: p.cx, y: p.cy), size, imageAspect, isFront)
        let w = p.w * d.w, h = p.h * d.h
        return CGRect(x: c.x - w / 2, y: c.y - h / 2, width: w, height: h)
    }
}
