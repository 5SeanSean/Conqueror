// Runs in the GitHub build.
import Foundation

let cases: [(String, Bool, String)] = [
    ("Do you know what your robot body is", false, "Do you know what your robot body is"),
    ("Robot follow me", true, "follow me"),
    ("Hey robot, what do you see?", true, "what do you see"),
    ("OK Robot", true, ""),
    ("Follow me robot", true, "Follow me"),
    ("Are you a robot", false, "Are you a robot"),
    ("Who built this robot?", false, "Who built this robot?"),
    ("Robots are cool", false, "Robots are cool"),
    ("What do you see", false, "What do you see"),
]
var bad = 0
for (text, named, command) in cases {
    let got = Wake.split(text)
    if got.named != named || got.command != command {
        bad += 1
        print("WRONG:", text, "->", got)
    }
}
print(bad == 0 ? "WAKE WORD OK" : "WAKE WORD WRONG")
exit(bad == 0 ? 0 : 1)
