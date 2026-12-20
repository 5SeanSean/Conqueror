import SwiftUI

struct OverlayView: View {
    @ObservedObject var cam: CameraManager

    var body: some View {
        GeometryReader { geo in
            let size = geo.size
            ZStack {
                ForEach(cam.people) { p in
                    boxView(p, Self.viewRect(p, size, cam.imageAspect, cam.isFront))
                }
                VStack {
                    HStack(alignment: .top) {
                        gyroHUD
                        Spacer()
                        bubbleLevel
                    }
                    Spacer()
                    descriptionPanel
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                .padding(.top, 50)
                .padding(.horizontal, 12)
                .padding(.bottom, 90)
            }
            .animation(.easeOut(duration: 0.14), value: cam.people)
        }
        .allowsHitTesting(false)
        .ignoresSafeArea()
    }

    @ViewBuilder private func boxView(_ p: PersonBox, _ rect: CGRect) -> some View {
        let c = p.held ? Color.yellow : Color.green
        RoundedRectangle(cornerRadius: 10)
            .stroke(c, lineWidth: 3)
            .frame(width: max(0, rect.width), height: max(0, rect.height))
            .position(x: rect.midX, y: rect.midY)
        Text("~" + String(format: "%.1f", p.distance) + " m")
            .font(.caption).bold().foregroundColor(.black)
            .padding(.horizontal, 6).padding(.vertical, 2)
            .background(c).cornerRadius(6)
            .position(x: rect.midX, y: max(14, rect.minY - 12))
    }

    private var gyroHUD: some View {
        let d = 180.0 / Double.pi
        return Text("roll " + String(format: "%.0f", cam.roll * d)
                    + "  pitch " + String(format: "%.0f", cam.pitch * d)
                    + "  yaw " + String(format: "%.0f", cam.yaw * d))
            .font(.caption2.monospaced()).foregroundColor(.white)
            .padding(8).background(.black.opacity(0.45)).cornerRadius(8)
    }

    private var bubbleLevel: some View {
        let k: CGFloat = 26
        let dx = max(-28, min(28, CGFloat(cam.roll) * k))
        let dy = max(-28, min(28, CGFloat(cam.pitch) * k))
        return ZStack {
            Circle().stroke(.white.opacity(0.6), lineWidth: 1.5).frame(width: 66, height: 66)
            Circle().stroke(.white.opacity(0.25), lineWidth: 1).frame(width: 22, height: 22)
            Circle().fill(.green).frame(width: 12, height: 12).offset(x: dx, y: dy)
        }
        .padding(8).background(.black.opacity(0.35)).clipShape(Circle())
    }

    private var descriptionPanel: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(String(cam.people.count) + (cam.people.count == 1 ? " person" : " people"))
                .font(.subheadline).bold().foregroundColor(.white)
            ForEach(cam.people) { p in
                Text("- " + Self.positionWord(p, cam.isFront) + ", ~"
                     + String(format: "%.1f", p.distance) + " m, " + p.posture)
                    .font(.caption).foregroundColor(.white.opacity(0.9))
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10).background(.black.opacity(0.45)).cornerRadius(10)
    }

    static func positionWord(_ p: PersonBox, _ isFront: Bool) -> String {
        var x = p.cx
        if isFront { x = 1 - x }
        if x < 0.33 { return "left" } else if x > 0.66 { return "right" } else { return "center" }
    }

    static func viewRect(_ p: PersonBox, _ size: CGSize, _ imageAspect: CGFloat, _ isFront: Bool) -> CGRect {
        let viewAspect = size.width / size.height
        var dispW: CGFloat, dispH: CGFloat, offX: CGFloat, offY: CGFloat
        if viewAspect > imageAspect {
            dispW = size.width; dispH = size.width / imageAspect
            offX = 0; offY = (size.height - dispH) / 2
        } else {
            dispH = size.height; dispW = size.height * imageAspect
            offY = 0; offX = (size.width - dispW) / 2
        }
        var cx = p.cx
        if isFront { cx = 1 - cx }
        let centerX = offX + cx * dispW
        let centerY = offY + p.cy * dispH
        let w = p.w * dispW
        let h = p.h * dispH
        return CGRect(x: centerX - w / 2, y: centerY - h / 2, width: w, height: h)
    }
}
