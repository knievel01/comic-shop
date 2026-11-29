// Apple Vision text recognition (macOS only). Usage: ocr IMAGE
// Prints one recognized line per row: "x0 y0 x1 y1<TAB>text", pixels, origin top left, sorted top to bottom.
import AppKit
import Vision

let path = CommandLine.arguments[1]
guard let img = NSImage(contentsOfFile: path),
      let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    FileHandle.standardError.write("cannot load \(path)\n".data(using: .utf8)!)
    exit(1)
}
let (w, h) = (Double(cg.width), Double(cg.height))
let req = VNRecognizeTextRequest()
req.recognitionLevel = .accurate
req.recognitionLanguages = ["de-DE"]
req.usesLanguageCorrection = false  // keep digits as printed
try VNImageRequestHandler(cgImage: cg, options: [:]).perform([req])
let lines = (req.results ?? []).compactMap { o -> (CGRect, String)? in
    guard let t = o.topCandidates(1).first else { return nil }
    let b = o.boundingBox
    return (CGRect(x: b.minX * w, y: (1 - b.maxY) * h, width: b.width * w, height: b.height * h), t.string)
}.sorted { $0.0.minY < $1.0.minY }
for (r, s) in lines {
    print(String(format: "%.0f %.0f %.0f %.0f\t", r.minX, r.minY, r.maxX, r.maxY) + s)
}
