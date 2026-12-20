import SwiftUI

struct OverlayView: View {
    @ObservedObject var cam: CameraManager

    static let CROSS_GAIN: Double = 2.0
    static let CROSS_SIGN_X: Double = 1
    static let CROSS_SIGN_Y: Double = 1

    var body: some View {
        GeometryReader { geo in
            let size = geo.size
            ZStack {
                reticle(size)
                ForEach(cam.people) { p in
                    boxView(p, Self.viewRect(p, size, cam.imageAspect, cam.isFront))
                }
                VStack {
                    HStack { gyroHUD; Spacer() }
                    Spacer()
                    descriptionPanel
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                .padding(.top, 50)
                .padding(.horizontal, 12)
                .padding(.bottom, 95)
            }
            .animation(.easeOut(duration: 0.14), value: cam.people)
        }
        .allowsHitTesting(false)
        .ignoresSafeArea()
    }

    private func reticle(_ size: CGSize) -> some View {
        let maxX = size.width * 0.45
        let maxY = size.height * 0.45
        let nx = max(-1, min(1, cam.gx * Self.CROSS_GAIN)) * Self.CROSS_SIGN_X
        let ny = max(-1, min(1, cam.gz * Self.CROSS_GAIN)) * Self.CROSS_SIGN_Y
        let ox = CGFloat(nx) * maxX
        let oy = CGFloat(ny) * maxY
        let col = Color.green.opacity(0.65)
        return ZStack {
            Rectangle().fill(col).frame(width: size.width, height: 1.5)
                .position(x: size.width / 2, y: size.height / 2 + oy)
            Rectangle().fill(col).frame(width: 1.5, height: size.height)
                .position(x: size.width / 2 + ox, y: size.height / 2)
        }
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
        VStack(alignment: .leading, spacing: 2) {
            Text("roll " + String(format: "%.0f", cam.rollDeg)
                 + "  pitch " + String(format: "%.0f", cam.pitchDeg)
                 + "  yaw " + String(format: "%.0f", cam.yawDeg))
            Text("brightness " + String(format: "%.1f", cam.brightness)
                 + "   torch " + cam.torchSetting.rawValue)
        }
        .font(.caption2.monospaced()).foregroundColor(.white)
        .padding(8).background(.black.opacity(0.45)).cornerRadius(8)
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
