// Runs in the GitHub build: the shipped object model must find the cup in cup.jpg, in the right place.
import CoreML
import Foundation
import Vision

let folder = URL(fileURLWithPath: CommandLine.arguments[1])
let compiled = try MLModel.compileModel(at: folder.appendingPathComponent("Models/ObjectDetector.mlpackage"))
guard let finder = ObjectFinder(modelAt: compiled) else { fatalError("the model didn't load") }
let handler = VNImageRequestHandler(url: folder.appendingPathComponent("ModelCheck/cup.jpg"), options: [:])
let started = Date()
try handler.perform([finder.request])
print("took", Int(Date().timeIntervalSince(started) * 1000), "ms")
for o in finder.results {
    print(o.label, String(format: "cx %.2f cy %.2f w %.2f h %.2f", o.rect.midX, o.rect.midY, o.rect.width, o.rect.height))
}
let want = CGRect(x: 0.375, y: 0.34, width: 0.37, height: 0.20)      // from the original model
let ok = finder.results.contains { o in
    o.label == "cup" && abs(o.rect.midX - want.midX) < 0.05 && abs(o.rect.midY - want.midY) < 0.05
        && abs(o.rect.width - want.width) < 0.08 && abs(o.rect.height - want.height) < 0.08
}
print(ok ? "OBJECT MODEL OK" : "OBJECT MODEL WRONG: no cup where it should be")
exit(ok ? 0 : 1)
