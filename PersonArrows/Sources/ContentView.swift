import SwiftUI

struct ContentView: View {
    @StateObject private var cam = CameraManager()

    var body: some View {
        ZStack {
            CameraPreview(session: cam.session).ignoresSafeArea()
            OverlayView(cam: cam)
            VStack {
                Spacer()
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
        .onAppear { cam.start() }
        .onDisappear { cam.stop() }
    }
}
