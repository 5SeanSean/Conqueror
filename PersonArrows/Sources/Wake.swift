import Foundation

/// Tells "Robot, follow me" (talking to it) from "what is your robot body" (just a word in the sentence).
enum Wake {
    static let NAME = "robot"

    /// Whether the robot was called by name, and what was said without the call. The rest of the sentence is
    /// never cut: only a "robot" at the very start (or "hey robot") or as the last word comes off.
    static func split(_ text: String) -> (named: Bool, command: String) {
        let edge = CharacterSet(charactersIn: " ,.!?")
        let said = text.trimmingCharacters(in: edge)
        for pattern in ["^((hey|hi|ok|okay|yo)[ ,]+)?" + NAME + "\\b[ ,.!?]*", "[ ,]+" + NAME + "$"] {
            if let r = said.range(of: pattern, options: [.regularExpression, .caseInsensitive]) {
                let rest = said.replacingCharacters(in: r, with: "").trimmingCharacters(in: edge)
                // "who built this robot", "a robot": still part of the sentence
                let before = said[..<r.lowerBound].split(separator: " ").last.map { $0.lowercased() } ?? ""
                if ["a", "an", "the", "this", "that", "your", "my", "what", "which", "any", "another", "real", "good"].contains(before) { continue }
                return (true, rest)
            }
        }
        return (false, text)
    }
}
