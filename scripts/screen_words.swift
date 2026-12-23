// The text on a picture, one line of it per line: `screen_words <picture.png>` (scripts/iphone_screen.py).
// The fast recognition: it runs on the CPU alone, and this Mac's GPU or Neural Engine may be measuring.
import Foundation
import Vision

guard CommandLine.arguments.count == 2 else {
    FileHandle.standardError.write("usage: screen_words <picture.png>\n".data(using: .utf8)!)
    exit(2)
}
let request = VNRecognizeTextRequest()
request.recognitionLevel = .fast
request.usesLanguageCorrection = false
do {
    try VNImageRequestHandler(url: URL(fileURLWithPath: CommandLine.arguments[1])).perform([request])
} catch {
    FileHandle.standardError.write("\(error)\n".data(using: .utf8)!)
    exit(1)
}
for line in request.results ?? [] {
    if let best = line.topCandidates(1).first { print(best.string) }
}
