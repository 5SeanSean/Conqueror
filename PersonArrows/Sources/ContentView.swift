import SwiftUI

struct ContentView: View {
    @StateObject private var cam = CameraManager()
    @StateObject private var link = RobotLink()
    @StateObject private var voice = VoiceInput()
    @State private var savedBrightness: CGFloat = 0.5

    var body: some View {
        ZStack {
            CameraPreview(session: cam.session).ignoresSafeArea()
            OverlayView(cam: cam)
            if cam.screenLight > 0 {
                // Front camera: the screen is the light. Wide white frame + white wash,
                // with display brightness forced to max.
                ZStack {
                    Color.white.opacity(0.55 * cam.screenLight)
                    Rectangle().strokeBorder(Color.white, lineWidth: 110)
                }
                .ignoresSafeArea()
                .allowsHitTesting(false)
            }
            VStack {
                RobotBar(link: link, voice: voice)
                Spacer()
                fovControl
                HStack(spacing: 14) {
                    Spacer()
                    Button {
                        cam.cycleTorch()
                    } label: {
                        VStack(spacing: 2) {
                            Image(systemName: "bolt.fill").font(.title3)
                            Text(cam.torchSetting.rawValue).font(.caption2).bold()
                        }
                        .padding(12)
                        .background(.black.opacity(0.5))
                        .foregroundColor(.white)
                        .clipShape(Circle())
                    }
                    Button {
                        cam.switchCamera()
                    } label: {
                        Image(systemName: "arrow.triangle.2.circlepath.camera")
                            .font(.title2)
                            .padding(16)
                            .background(.black.opacity(0.5))
                            .foregroundColor(.white)
                            .clipShape(Circle())
                    }
                }
                .padding()
            }
        }
        .onAppear {
            cam.link = link
            link.onFlip = { cam.switchCamera() }
            link.onZoom = { cam.setZoom($0) }
            try? RobotAudio.configure(mic: false)
            voice.attach(link)
            cam.start()
            link.listenForCable()
            if !link.host.isEmpty && !link.token.isEmpty { link.connect() }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.willEnterForegroundNotification)) { _ in
            link.listenForCable()
        }
        .onDisappear { cam.stop() }
        .onChange(of: cam.screenLight > 0) { on in
            if on { savedBrightness = UIScreen.main.brightness; UIScreen.main.brightness = 1.0 }
            else { UIScreen.main.brightness = savedBrightness }
        }
    }

    /// Real camera FOV (zoom). Left = narrow/zoomed in, right = widest lens.
    private var fovControl: some View {
        let lo: Double = cam.fovMinDeg
        let hi: Double = max(cam.fovMaxDeg, lo + 1)
        let label: String = String(format: "FOV %.0f°", cam.fovDeg)
        return HStack(spacing: 8) {
            Text(label)
                .font(.caption.monospaced()).foregroundColor(.white)
                .frame(width: 68, alignment: .leading)
            Slider(value: Binding(get: { min(hi, max(lo, cam.fovUserDeg > 0 ? cam.fovUserDeg : cam.fovDeg)) },
                                  set: { cam.setFov($0) }),
                   in: lo...hi, step: 1)
            Button("1x") { cam.setFov(0) }
                .font(.caption2.bold())
                .foregroundColor(cam.fovUserDeg > 0 ? .yellow : .white.opacity(0.5))
        }
        .padding(.horizontal, 12).padding(.vertical, 6)
        .background(.black.opacity(0.45)).cornerRadius(10)
        .padding(.horizontal, 12)
    }
}
