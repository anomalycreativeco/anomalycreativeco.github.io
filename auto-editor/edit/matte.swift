// matte — person matte (speaker cut-out mask) for a stretch of a video.
//
//   matte <video> <start_seconds> <duration_seconds> <out_dir> [fps=30]
//
// Writes 8-bit grayscale PNGs 0000.png, 0001.png, ... into <out_dir>, one per
// output frame (frame k shows the video at start + k/fps), the same pixel size
// as the upright video frame: white where a person is, black elsewhere, soft
// edges kept. A frame with no person comes out all black.
//
// Prints "matte: N frames, WxH, S.SS s" and exits 0. Any error prints one line
// to stderr and exits 1.
//
// Build:  swiftc -O matte.swift -o matte

import Foundation
import AVFoundation
import CoreGraphics
import CoreMedia
import CoreVideo
import ImageIO
import Vision

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(("matte: " + message + "\n").data(using: .utf8)!)
    exit(1)
}

// ---------------------------------------------------------------- arguments

let args = CommandLine.arguments
guard args.count == 5 || args.count == 6 else {
    fail("usage: matte <video> <start_seconds> <duration_seconds> <out_dir> [fps=30]")
}
let videoPath = args[1]
guard let startSec = Double(args[2]), startSec.isFinite, startSec >= 0 else {
    fail("start_seconds must be a number, 0 or more")
}
guard let durationSec = Double(args[3]), durationSec.isFinite, durationSec > 0 else {
    fail("duration_seconds must be a number above 0")
}
let outDir = args[4]
var fps = 30.0
if args.count == 6 {
    guard let f = Double(args[5]), f.isFinite, f > 0, f <= 240 else {
        fail("fps must be a number between 0 and 240")
    }
    fps = f
}
let frameCount = Int((durationSec * fps).rounded())
guard frameCount >= 1 else { fail("duration is shorter than one frame") }
guard frameCount <= 9999 else { fail("too many frames for 4-digit names (limit 9999)") }

guard FileManager.default.isReadableFile(atPath: videoPath) else {
    fail("cannot read video: \(videoPath)")
}
do {
    try FileManager.default.createDirectory(atPath: outDir, withIntermediateDirectories: true)
} catch {
    fail("cannot create output folder: \(outDir)")
}

let clock = Date()

// -------------------------------------------------------------------- video

let asset = AVURLAsset(url: URL(fileURLWithPath: videoPath),
                       options: [AVURLAssetPreferPreciseDurationAndTimingKey: true])
guard let track = asset.tracks(withMediaType: .video).first else {
    fail("no video track in \(videoPath)")
}

// Upright size and the orientation Vision needs to see the frame upright.
let transform = track.preferredTransform
let natural = track.naturalSize
let uprightRect = CGRect(origin: .zero, size: natural).applying(transform)
let outW = Int(abs(uprightRect.width).rounded())
let outH = Int(abs(uprightRect.height).rounded())
guard outW > 0, outH > 0 else { fail("video has no picture size") }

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
let frameOrientation = orientation(for: transform)

let trackRange = track.timeRange
let trackEnd = CMTimeGetSeconds(CMTimeRangeGetEnd(trackRange))
guard startSec < trackEnd else {
    fail(String(format: "start %.2f s is past the end of the video (%.2f s)", startSec, trackEnd))
}

// Decode straight through from a little before the start, so the frame that
// is on screen at `start` is always in hand. Frames are then picked by their
// own timestamps, so nothing can drift.
let reader: AVAssetReader
do { reader = try AVAssetReader(asset: asset) } catch {
    fail("cannot open video for reading: \(error.localizedDescription)")
}
let readFrom = max(0.0, startSec - 1.0)
let readTo = min(trackEnd, startSec + durationSec + 1.0)
reader.timeRange = CMTimeRange(
    start: CMTime(seconds: readFrom, preferredTimescale: 90000),
    end: CMTime(seconds: readTo, preferredTimescale: 90000))
let output = AVAssetReaderTrackOutput(track: track, outputSettings: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
])
output.alwaysCopiesSampleData = false
guard reader.canAdd(output) else { fail("cannot decode this video's picture track") }
reader.add(output)
guard reader.startReading() else {
    fail("cannot start reading video: \(reader.error?.localizedDescription ?? "unknown error")")
}

struct Frame {
    let buffer: CVPixelBuffer
    let time: Double
}

func nextFrame() -> Frame? {
    while let sample = output.copyNextSampleBuffer() {
        guard let buffer = CMSampleBufferGetImageBuffer(sample) else { continue }
        let t = CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(sample))
        guard t.isFinite else { continue }
        return Frame(buffer: buffer, time: t)
    }
    if reader.status == .failed {
        fail("video decode failed: \(reader.error?.localizedDescription ?? "unknown error")")
    }
    return nil
}

// ------------------------------------------------------------------- matte

let request = VNGeneratePersonSegmentationRequest()
request.outputPixelFormat = kCVPixelFormatType_OneComponent8
request.qualityLevel = .accurate
var triedBalanced = false

let gray = CGColorSpaceCreateDeviceGray()
guard let canvas = CGContext(data: nil, width: outW, height: outH, bitsPerComponent: 8,
                             bytesPerRow: outW, space: gray,
                             bitmapInfo: CGImageAlphaInfo.none.rawValue) else {
    fail("cannot allocate a \(outW)x\(outH) frame")
}
canvas.interpolationQuality = .high
let fullRect = CGRect(x: 0, y: 0, width: outW, height: outH)

func runSegmentation(_ buffer: CVPixelBuffer) -> CVPixelBuffer? {
    while true {
        let handler = VNImageRequestHandler(cvPixelBuffer: buffer,
                                            orientation: frameOrientation, options: [:])
        do {
            try handler.perform([request])
            return request.results?.first?.pixelBuffer
        } catch {
            if request.qualityLevel == .accurate && !triedBalanced {
                triedBalanced = true
                request.qualityLevel = .balanced
                continue
            }
            fail("person segmentation failed: \(error.localizedDescription)")
        }
    }
}

// Returns the PNG bytes of the full-size matte for one video frame.
func mattePNG(for buffer: CVPixelBuffer) -> Data {
    canvas.setFillColor(gray: 0, alpha: 1)
    canvas.fill(fullRect)

    if let mask = runSegmentation(buffer) {
        CVPixelBufferLockBaseAddress(mask, .readOnly)
        let w = CVPixelBufferGetWidth(mask)
        let h = CVPixelBufferGetHeight(mask)
        let rowBytes = CVPixelBufferGetBytesPerRow(mask)
        if let base = CVPixelBufferGetBaseAddress(mask), w > 0, h > 0 {
            let data = Data(bytes: base, count: rowBytes * h)
            if let provider = CGDataProvider(data: data as CFData),
               let image = CGImage(width: w, height: h, bitsPerComponent: 8, bitsPerPixel: 8,
                                   bytesPerRow: rowBytes, space: gray,
                                   bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
                                   provider: provider, decode: nil, shouldInterpolate: true,
                                   intent: .defaultIntent) {
                canvas.draw(image, in: fullRect)
            }
        }
        CVPixelBufferUnlockBaseAddress(mask, .readOnly)
    }

    guard let image = canvas.makeImage() else { fail("cannot build matte image") }
    let png = NSMutableData()
    guard let dest = CGImageDestinationCreateWithData(png, "public.png" as CFString, 1, nil) else {
        fail("cannot start PNG writer")
    }
    CGImageDestinationAddImage(dest, image, nil)
    guard CGImageDestinationFinalize(dest) else { fail("cannot encode PNG") }
    return png as Data
}

// -------------------------------------------------------------------- loop

let epsilon = 0.001  // a timestamp this close to the target counts as "on time"
var current: Frame? = nil
var lookahead: Frame? = nextFrame()
guard lookahead != nil else { fail("no frames could be decoded at \(startSec) s") }

var lastTime = -Double.infinity
var lastPNG: Data? = nil
var written = 0

for k in 0..<frameCount {
    let target = startSec + Double(k) / fps
    if target >= trackEnd + epsilon { break }  // ran off the end of the video

    while let next = lookahead, next.time <= target + epsilon {
        current = next
        lookahead = nextFrame()
    }
    guard let frame = current ?? lookahead else { break }

    autoreleasepool {
        // Same source frame as last time (output fps above the video's): reuse.
        let png: Data
        if let cached = lastPNG, frame.time == lastTime {
            png = cached
        } else {
            png = mattePNG(for: frame.buffer)
            lastPNG = png
            lastTime = frame.time
        }
        let path = (outDir as NSString).appendingPathComponent(String(format: "%04d.png", k))
        do {
            try png.write(to: URL(fileURLWithPath: path), options: .atomic)
        } catch {
            fail("cannot write \(path)")
        }
    }
    written += 1
}
reader.cancelReading()

guard written > 0 else { fail("no frames written") }
print(String(format: "matte: %d frames, %dx%d, %.2f s", written, outW, outH,
             Date().timeIntervalSince(clock)))
exit(0)
