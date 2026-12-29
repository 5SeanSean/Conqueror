import AVFoundation

/// Sound setup shared by the mic and the robot's voice. Always the loudspeaker, and never muted by the silent switch.
enum RobotAudio {
    static func configure(mic: Bool) throws {
        let a = AVAudioSession.sharedInstance()
        if mic {
            try a.setCategory(.playAndRecord, mode: .default, options: [.defaultToSpeaker])
        } else {
            try a.setCategory(.playback, mode: .spokenAudio, options: [.duckOthers])
        }
        try a.setActive(true)
        if mic { try? a.overrideOutputAudioPort(.speaker) }
    }
}
