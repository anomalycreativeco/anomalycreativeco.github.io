// faces — where each face is, and how open its mouth is, through a stretch of a video.
//
//   faces <video> <start_seconds> <duration_seconds> [fps=10]
//
// Prints one line of JSON per sampled frame:
//   {"t": 431.2, "faces": [{"x": 0.31, "y": 0.42, "w": 0.09, "h": 0.16, "m": 0.21}]}
// t is the video's own time. x, y are the face's middle and w, h its size, as parts of the upright
// frame (0 to 1, y counted from the top). m is how far the lips are apart, as a part of the face's height.
// Between them, a line {"t": 433.016, "d": 31.5} for any frame whose picture changed a lot from the frame before
// (d is the average change in brightness, 0 to 255): a camera cut.
// follow.py reads this to keep a vertical crop on whoever is speaking.
//
// Any error prints one line to stderr and exits 1.
//
// Build:  swiftc -O faces.swift -o faces

import Foundation
import AVFoundation
import CoreMedia
import CoreVideo
import ImageIO
import Vision

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(("faces: " + message + "\n").data(using: .utf8)!)
    exit(1)
}

let args = CommandLine.arguments
guard args.count == 4 || args.count == 5 else { fail("usage: faces <video> <start_seconds> <duration_seconds> [fps=10]") }
let videoPath = args[1]
guard let startSec = Double(args[2]), startSec.isFinite, startSec >= 0 else { fail("start_seconds must be a number, 0 or more") }
guard let durationSec = Double(args[3]), durationSec.isFinite, durationSec > 0 else { fail("duration_seconds must be a number above 0") }
var fps = 10.0
if args.count == 5 {
    guard let f = Double(args[4]), f.isFinite, f > 0, f <= 60 else { fail("fps must be a number between 0 and 60") }
    fps = f
}
guard FileManager.default.isReadableFile(atPath: videoPath) else { fail("cannot read video: \(videoPath)") }

let asset = AVURLAsset(url: URL(fileURLWithPath: videoPath), options: [AVURLAssetPreferPreciseDurationAndTimingKey: true])
guard let track = asset.tracks(withMediaType: .video).first else { fail("no video track in \(videoPath)") }

func orientation(for t: CGAffineTransform) -> CGImagePropertyOrientation {
    let mirrored = (t.a * t.d - t.b * t.c) < 0
    let quarterTurns = (Int((atan2(t.b, t.a) / (.pi / 2)).rounded()) % 4 + 4) % 4
    if !mirrored {
        switch quarterTurns {
        case 1: return .right
        case 2: return .down
        case 3: return .left
        default: return .up
        }
    }
    switch quarterTurns {
    case 1: return .leftMirrored
    case 2: return .downMirrored
    case 3: return .rightMirrored
    default: return .upMirrored
    }
}
let frameOrientation = orientation(for: track.preferredTransform)

let trackEnd = CMTimeGetSeconds(CMTimeRangeGetEnd(track.timeRange))
guard startSec < trackEnd else { fail(String(format: "start %.2f s is past the end of the video (%.2f s)", startSec, trackEnd)) }

let reader: AVAssetReader
do { reader = try AVAssetReader(asset: asset) } catch { fail("cannot open video for reading: \(error.localizedDescription)") }
reader.timeRange = CMTimeRange(start: CMTime(seconds: startSec, preferredTimescale: 90000),
                               end: CMTime(seconds: min(trackEnd, startSec + durationSec), preferredTimescale: 90000))
let output = AVAssetReaderTrackOutput(track: track, outputSettings: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
])
output.alwaysCopiesSampleData = false
guard reader.canAdd(output) else { fail("cannot decode this video's picture track") }
reader.add(output)
guard reader.startReading() else { fail("cannot start reading video: \(reader.error?.localizedDescription ?? "unknown error")") }

// A coarse picture of the frame's brightness, 32 by 18, to tell when the camera cuts.
func coarse(_ buffer: CVPixelBuffer) -> [Double] {
    CVPixelBufferLockBaseAddress(buffer, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
    guard let base = CVPixelBufferGetBaseAddressOfPlane(buffer, 0) else { return [] }
    let w = CVPixelBufferGetWidthOfPlane(buffer, 0), h = CVPixelBufferGetHeightOfPlane(buffer, 0)
    let row = CVPixelBufferGetBytesPerRowOfPlane(buffer, 0)
    let p = base.assumingMemoryBound(to: UInt8.self)
    var cells = [Double](repeating: 0, count: 32 * 18)
    for cy in 0..<18 {
        for cx in 0..<32 {
            var sum = 0
            for k in 0..<4 {
                for j in 0..<4 {
                    let x = min(w - 1, (cx * 8 + 1 + j * 2) * w / 256), y = min(h - 1, (cy * 8 + 1 + k * 2) * h / 144)
                    sum += Int(p[y * row + x])
                }
            }
            cells[cy * 32 + cx] = Double(sum) / 16
        }
    }
    return cells
}

let out = FileHandle.standardOutput
var due = startSec
var count = 0
var before: [Double] = []
while let sample = output.copyNextSampleBuffer() {
    guard let buffer = CMSampleBufferGetImageBuffer(sample) else { continue }
    let t = CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(sample))
    guard t.isFinite else { continue }
    let now = coarse(buffer)                             // every frame: how much the picture changed from the one before
    if before.count == now.count, !now.isEmpty {
        var change = 0.0
        for i in 0..<now.count { change += abs(now[i] - before[i]) }
        change /= Double(now.count)
        if change > 4 { out.write(String(format: "{\"t\": %.3f, \"d\": %.2f}\n", t, change).data(using: .utf8)!) }
    }
    before = now
    guard t >= due - 0.0005 else { continue }
    due = max(due + 1.0 / fps, t + 0.5 / fps)

    let request = VNDetectFaceLandmarksRequest()
    let handler = VNImageRequestHandler(cvPixelBuffer: buffer, orientation: frameOrientation, options: [:])
    var faces: [String] = []
    do {
        try handler.perform([request])
        for face in request.results ?? [] {
            let b = face.boundingBox                     // parts of the frame, y counted from the bottom
            var open = 0.0
            if let lips = face.landmarks?.innerLips?.normalizedPoints, lips.count >= 3 {
                let ys = lips.map { Double($0.y) }       // parts of the face box
                open = (ys.max() ?? 0) - (ys.min() ?? 0)
            }
            faces.append(String(format: "{\"x\": %.4f, \"y\": %.4f, \"w\": %.4f, \"h\": %.4f, \"m\": %.4f}",
                                b.midX, 1 - b.midY, b.width, b.height, open))
        }
    } catch {
        // a frame Vision cannot read is written as a frame with no faces
    }
    out.write(String(format: "{\"t\": %.3f, \"faces\": [%@]}\n", t, faces.joined(separator: ", ")).data(using: .utf8)!)
    count += 1
}
if reader.status == .failed { fail("the video stopped decoding: \(reader.error?.localizedDescription ?? "unknown error")") }
guard count > 0 else { fail("no frames were read in that stretch") }
