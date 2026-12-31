// Runs in the GitHub build. Outlines need Apple's own model, which build machines may not have, so
// finding nothing only gets reported. Finding the cup in the wrong place fails.
import Foundation
import ImageIO

let url = URL(fileURLWithPath: CommandLine.arguments[1]) as CFURL
guard let src = CGImageSourceCreateWithURL(url, nil), let image = CGImageSourceCreateImageAtIndex(src, 0, nil) else { fatalError("no picture") }
guard let map = ShapeFinder.find(image), map.labels.contains(where: { $0 > 0 }) else {
    print("SHAPES NOT CHECKED: this machine can't run the outliner")
    exit(0)
}
for y in stride(from: 0, to: map.h, by: 8) {
    print((0..<(map.w / 3)).map { map.labels[y * map.w + $0 * 3] == 0 ? "." : String(map.labels[y * map.w + $0 * 3]) }.joined())
}
func label(_ x: Double, _ y: Double) -> UInt8 { map.labels[Int(y * Double(map.h)) * map.w + Int(x * Double(map.w))] }
let ok = label(0.56, 0.44) > 0 && label(0.5, 0.15) == 0 && label(0.5, 0.85) == 0      // the cup, and the blank above and below
print(ok ? "SHAPES OK" : "SHAPES WRONG: the cup isn't outlined")
exit(ok ? 0 : 1)
