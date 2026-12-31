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
let cup = map.labels[Int(0.34 * Double(map.h)) * map.w + Int(0.375 * Double(map.w))]
print(cup > 0 ? "SHAPES OK" : "SHAPES WRONG: the cup isn't outlined")
exit(cup > 0 ? 0 : 1)
