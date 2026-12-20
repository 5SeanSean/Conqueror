import SwiftUI

struct ContentView: View {
    @StateObject private var cam = CameraManager()

    var body: some View {
        ZStack {
            CameraPreview(session: cam.session).ignoresSafeArea()
            OverlayView(people: cam.people).ignoresSafeArea()

            VStack {
                Spacer()
                HStack {
                    Text("\(cam.people.count) " + (cam.people.count == 1 ? "person" : "people"))
                        .font(.headline)
                        .foregroundColor(.white)
                        .padding(.horizontal, 12).padding(.vertical, 8)
                        .background(.black.opacity(0.5))
                        .clipShape(Capsule())

                    Spacer()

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
