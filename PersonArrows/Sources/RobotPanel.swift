import SwiftUI

/// Connection status, STOP and mic along the top of the camera view.
struct RobotBar: View {
    @ObservedObject var link: RobotLink
    @ObservedObject var voice: VoiceInput
    @State private var showSettings = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                Button { showSettings = true } label: {
                    HStack(spacing: 6) {
                        Circle().fill(color).frame(width: 10, height: 10)
                        Text(label).font(.subheadline).bold().lineLimit(1)
                    }
                    .padding(.horizontal, 12).padding(.vertical, 10)
                    .background(.black.opacity(0.55)).foregroundColor(.white).clipShape(Capsule())
                }
                Spacer()
                if link.isConnected {
                    Button { link.setMuted(!link.muted) } label: {
                        Image(systemName: link.muted ? "speaker.slash.fill" : "speaker.wave.2.fill")
                            .padding(12).background(link.muted ? Color.black.opacity(0.55) : Color.green)
                            .foregroundColor(.white).clipShape(Circle())
                    }
                    .accessibilityLabel(link.muted ? "Unmute the robot" : "Mute the robot")
                    Button { voice.toggle() } label: {
                        Image(systemName: voice.on ? "mic.fill" : "mic.slash.fill")
                            .padding(12).background(voice.on ? Color.green : Color.black.opacity(0.55))
                            .foregroundColor(.white).clipShape(Circle())
                    }
                    .accessibilityLabel(voice.on ? "Turn the mic off" : "Turn the mic on")
                    Button { link.sendStop() } label: {
                        Text("STOP").font(.headline).padding(.horizontal, 18).padding(.vertical, 12)
                            .background(Color.red).foregroundColor(.white).clipShape(Capsule())
                    }
                }
            }
            if link.isConnected {
                Text(state).font(.caption).bold().foregroundColor(.white)
                    .padding(.horizontal, 8).padding(.vertical, 4)
                    .background(state == "Listening" ? Color.green.opacity(0.7) : Color.black.opacity(0.55)).cornerRadius(8)
            }
            if !caption.isEmpty {
                Text(caption).font(.caption).foregroundColor(.white)
                    .padding(8).background(.black.opacity(0.55)).cornerRadius(8)
            }
        }
        .padding(.horizontal)
        .sheet(isPresented: $showSettings) { RobotSettings(link: link) }
        .onChange(of: link.isConnected) { voice.connection($0) }
    }

    private var state: String {
        if link.speaking { return "Speaking" }
        if link.waiting { return "Thinking..." }
        return voice.on ? "Listening" : "Mic off"
    }

    private var caption: String {
        if !voice.problem.isEmpty { return voice.problem }
        if voice.on && !voice.hearing.isEmpty { return "You: " + voice.hearing }
        if link.waiting { return "You: " + link.lastAsked }
        return link.lastSaid.isEmpty ? "" : "Robot: " + link.lastSaid
    }

    private var label: String {
        switch link.status {
        case .off: return "Connect robot"
        case .connecting: return "Connecting"
        case .connected: return link.byCable ? "Cable" : "Wi-Fi"        // short, so the buttons fit
        case .failed(let why): return why
        }
    }

    private var color: Color {
        switch link.status {
        case .off: return .gray
        case .connecting: return .yellow
        case .connected: return .green
        case .failed: return .red
        }
    }
}

struct RobotSettings: View {
    @ObservedObject var link: RobotLink
    @Environment(\.dismiss) private var dismiss
    @AppStorage("needsName") private var needsName = false

    var body: some View {
        NavigationView {
            Form {
                Section(footer: Text("Only needed for Wi-Fi. Run \"robot status\" on the Jetson to see both. With a cable, just plug in.")) {
                    TextField("Jetson address, like 10.0.0.76", text: $link.host)
                        .keyboardType(.URL).autocapitalization(.none).disableAutocorrection(true)
                    SecureField("Token", text: $link.token)
                }
                Section(footer: Text("Turn this on if it answers the TV or other people. \"Stop\" always works.")) {
                    Toggle("Only listen when I say \"Robot\"", isOn: $needsName)
                }
                Section {
                    Button("Connect") { link.listenForCable(); link.connect(); dismiss() }
                    if link.status != .off {
                        Button("Disconnect", role: .destructive) { link.disconnect(); dismiss() }
                    }
                }
            }
            .navigationTitle("Robot")
            .toolbar { Button("Done") { dismiss() } }
        }
    }
}
