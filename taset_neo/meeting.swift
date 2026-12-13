// Bounded meeting capture for macOS 15+ (ScreenCaptureKit).
//
//   meeting list
//   meeting record WINDOW_ID PID APP SECONDS DIRECTORY [--save-frames] [--no-microphone]
//   meeting selftest
//
// record captures, for one explicitly selected window/application and at most SECONDS seconds:
//   system.wav      audio of the selected application only (this process's own audio excluded)
//   microphone.wav  the default microphone, as a separate track (not with --no-microphone: then the microphone
//                   is never requested, authorised, opened or written, and no microphone track is announced)
//   meeting.json    per-track offsets on one shared clock, so transcripts can be aligned
// and prints JSON Lines on stdout: ready, screen (periodic OCR of the selected window), finished.
// With the optional trailing --save-frames (off by default), each changed OCR-sampled image of the selected window
// is also kept as a private frame-000001.jpg (0600, flat, atomic, never overwritten) and announced with
// {"type":"keyframe","file":...,"captured_at":...} before its screen text. Capped per frame, by count and at
// 128 MiB in total; reaching a cap warns on stderr and audio continues. No video is recorded.
// A newline on stdin, or stdin EOF, stops the recording early. Nothing is captured until `record` is run.
import AVFoundation
import AppKit
import CoreGraphics
import CryptoKit
import CoreMedia
import Darwin
import Foundation
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers
import Vision

let outputRate = 16_000
let maxSeconds = 7_200
let ocrInterval = 5.0
let maxScreenText = 20_000
let frameMaxBytes = 8 * 1024 * 1024
let frameMaxCount = 5_000
let frameBudgetBytes = 128 * 1024 * 1024
let gapThreshold = 800  // samples (50 ms) of timeline jump before silence is inserted

struct Failure: LocalizedError {
    let errorDescription: String?
    init(_ message: String) { errorDescription = message }
}

// MARK: output

let outputLock = NSLock()

func emit(_ event: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: event, options: [.sortedKeys]) else { return }
    outputLock.lock()
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data([10]))
    outputLock.unlock()
}

func isoNow() -> String {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return f.string(from: Date())
}

func hostSeconds() -> Double { CMClockGetTime(CMClockGetHostTimeClock()).seconds }

// MARK: private directory and files

func requirePrivateDirectory(_ path: String) throws {
    var st = stat()
    guard lstat(path, &st) == 0 else { throw Failure("Directory does not exist: " + path) }
    guard (st.st_mode & S_IFMT) == S_IFDIR else { throw Failure("Not a real directory (symlinks are refused): " + path) }
    guard st.st_uid == getuid() else { throw Failure("Directory is not owned by the current user.") }
    guard st.st_mode & 0o077 == 0 else { throw Failure("Directory must be private (chmod 700).") }
}

func createExclusive(_ path: String) throws -> Int32 {
    let fd = open(path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600)
    guard fd >= 0 else { throw Failure("Cannot create " + path + ": " + String(cString: strerror(errno))) }
    return fd
}

// MARK: audio samples

/// Streaming area resampler to mono 16 kHz. Down-sampling averages the covered input span.
struct Resampler {
    let step: Double
    var acc = 0.0
    var filled = 0.0
    init(from rate: Double) { step = rate / Double(outputRate) }
    mutating func push(_ input: [Float], into out: inout [Float]) {
        for x in input {
            var w = 1.0
            while w > 1e-12 {
                let take = min(w, step - filled)
                acc += Double(x) * take
                filled += take
                w -= take
                if filled >= step - 1e-9 {
                    out.append(Float(acc / step))
                    acc = 0
                    filled = 0
                }
            }
        }
    }
}

/// Mono Float samples from an LPCM sample buffer (float32 or int16/int32, interleaved or planar).
func monoSamples(_ sb: CMSampleBuffer) -> (samples: [Float], rate: Double)? {
    guard CMSampleBufferDataIsReady(sb),
          let fd = CMSampleBufferGetFormatDescription(sb),
          let p = CMAudioFormatDescriptionGetStreamBasicDescription(fd)?.pointee,
          p.mFormatID == kAudioFormatLinearPCM, p.mChannelsPerFrame > 0, p.mSampleRate > 0 else { return nil }
    let frames = CMSampleBufferGetNumSamples(sb)
    guard frames > 0 else { return nil }
    var needed = 0
    guard CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
        sb, bufferListSizeNeededOut: &needed, bufferListOut: nil, bufferListSize: 0,
        blockBufferAllocator: nil, blockBufferMemoryAllocator: nil, flags: 0, blockBufferOut: nil) == noErr,
          needed > 0 else { return nil }
    let raw = UnsafeMutableRawPointer.allocate(byteCount: needed, alignment: 16)
    defer { raw.deallocate() }
    let list = raw.bindMemory(to: AudioBufferList.self, capacity: 1)
    var block: CMBlockBuffer?
    guard CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
        sb, bufferListSizeNeededOut: nil, bufferListOut: list, bufferListSize: needed,
        blockBufferAllocator: nil, blockBufferMemoryAllocator: nil,
        flags: kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment, blockBufferOut: &block) == noErr else { return nil }
    let buffers = UnsafeMutableAudioBufferListPointer(list)
    let planar = p.mFormatFlags & kAudioFormatFlagIsNonInterleaved != 0
    let isFloat = p.mFormatFlags & kAudioFormatFlagIsFloat != 0
    let channels = Int(p.mChannelsPerFrame)

    func sample(_ data: UnsafeRawPointer, _ index: Int) -> Float? {
        switch (isFloat, p.mBitsPerChannel) {
        case (true, 32): return data.loadUnaligned(fromByteOffset: index * 4, as: Float.self)
        case (false, 16): return Float(data.loadUnaligned(fromByteOffset: index * 2, as: Int16.self)) / 32768
        case (false, 32): return Float(data.loadUnaligned(fromByteOffset: index * 4, as: Int32.self)) / 2147483648
        default: return nil
        }
    }
    var mono = [Float](repeating: 0, count: frames)
    if planar {
        guard buffers.count >= channels else { return nil }
        for c in 0..<channels {
            guard let data = buffers[c].mData else { return nil }
            let available = Int(buffers[c].mDataByteSize) / max(1, Int(p.mBitsPerChannel) / 8)
            for i in 0..<min(frames, available) {
                guard let v = sample(UnsafeRawPointer(data), i) else { return nil }
                mono[i] += v / Float(channels)
            }
        }
    } else {
        guard let first = buffers.first, let data = first.mData else { return nil }
        let available = Int(first.mDataByteSize) / max(1, Int(p.mBitsPerChannel) / 8) / channels
        for i in 0..<min(frames, available) {
            var sum: Float = 0
            for c in 0..<channels {
                guard let v = sample(UnsafeRawPointer(data), i * channels + c) else { return nil }
                sum += v
            }
            mono[i] = sum / Float(channels)
        }
    }
    return (mono, p.mSampleRate)
}

// MARK: track writer

struct TrackSummary {
    let path: String
    let offsetMs: Double
    let samples: Int
    let durationMs: Double
    let gapMs: Double
    let peak: Double
}

/// One mono 16-bit 16 kHz WAV. All calls must come from one serial queue.
final class Track {
    let name: String
    let path: String
    private let fd: Int32
    private let limit: Int
    private(set) var firstPTS: Double?
    private(set) var written = 0
    private var gapSamples = 0
    private var peak: Float = 0
    private var sourceRate = 0.0
    private var resampler: Resampler?
    private var pending = Data()
    private var closed = false

    init(name: String, directory: String, maxSamples: Int) throws {
        self.name = name
        path = directory + "/" + name + ".wav"
        fd = try createExclusive(path)
        limit = maxSamples
        var header = Data(count: 44)
        guard write(fd, [UInt8](header), 44) == 44 else { throw Failure("Cannot write WAV header.") }
        header.removeAll()
    }

    func ingest(_ sb: CMSampleBuffer) {
        guard let (samples, rate) = monoSamples(sb) else { return }
        feed(samples, rate: rate, pts: CMSampleBufferGetPresentationTimeStamp(sb).seconds)
    }

    func feed(_ samples: [Float], rate: Double, pts: Double) {
        guard !closed, pts.isFinite, rate > 0 else { return }
        if firstPTS == nil { firstPTS = pts }
        if rate != sourceRate { sourceRate = rate; resampler = Resampler(from: rate) }
        let target = Int(((pts - firstPTS!) * Double(outputRate)).rounded())
        if target - written > gapThreshold {
            let gap = min(target - written, limit - written)
            if gap > 0 { append([Float](repeating: 0, count: gap)); gapSamples += gap }
        }
        var out: [Float] = []
        out.reserveCapacity(samples.count * outputRate / Int(rate) + 2)
        resampler!.push(samples, into: &out)
        append(out)
    }

    private func append(_ floats: [Float]) {
        let room = limit - written
        guard room > 0, !floats.isEmpty else { return }
        for f in floats.prefix(room) {
            let c = max(-1, min(1, f))
            peak = max(peak, abs(c))
            var v = Int16((c * 32767).rounded())
            withUnsafeBytes(of: &v) { pending.append(contentsOf: $0) }
        }
        written += min(room, floats.count)
        if pending.count >= 65_536 { flush() }
    }

    private func flush() {
        pending.withUnsafeBytes { buf in
            var offset = 0
            while offset < buf.count {
                let n = Darwin.write(fd, buf.baseAddress! + offset, buf.count - offset)
                if n <= 0 { break }
                offset += n
            }
        }
        pending.removeAll(keepingCapacity: true)
    }

    func finish(sharedStart t0: Double) -> TrackSummary {
        if !closed {
            flush()
            var h = Data()
            func u32(_ v: UInt32) { var x = v.littleEndian; withUnsafeBytes(of: &x) { h.append(contentsOf: $0) } }
            func u16(_ v: UInt16) { var x = v.littleEndian; withUnsafeBytes(of: &x) { h.append(contentsOf: $0) } }
            let bytes = UInt32(written * 2)
            h.append(contentsOf: Array("RIFF".utf8)); u32(36 + bytes); h.append(contentsOf: Array("WAVEfmt ".utf8))
            u32(16); u16(1); u16(1); u32(UInt32(outputRate)); u32(UInt32(outputRate * 2)); u16(2); u16(16)
            h.append(contentsOf: Array("data".utf8)); u32(bytes)
            _ = h.withUnsafeBytes { pwrite(fd, $0.baseAddress, 44, 0) }
            fsync(fd)
            close(fd)
            closed = true
        }
        let offset = firstPTS.map { ($0 - t0) * 1000 } ?? 0
        return TrackSummary(path: path, offsetMs: (offset * 10).rounded() / 10, samples: written,
                            durationMs: Double(written) * 1000 / Double(outputRate),
                            gapMs: Double(gapSamples) * 1000 / Double(outputRate), peak: Double(peak))
    }
}

func describe(_ s: TrackSummary?) -> Any {
    guard let s else { return NSNull() }
    return ["path": s.path, "offset_ms": s.offsetMs, "samples": s.samples, "sample_rate": outputRate,
            "duration_ms": s.durationMs, "gap_filled_ms": s.gapMs, "peak": (s.peak * 1000).rounded() / 1000] as [String: Any]
}

// MARK: stop control

final class Stopper: @unchecked Sendable {
    private let lock = NSLock()
    private var value: String?
    var reason: String? { lock.lock(); defer { lock.unlock() }; return value }
    func request(_ why: String) { lock.lock(); if value == nil { value = why }; lock.unlock() }
}

// MARK: keyframes

func warn(_ message: String) { FileHandle.standardError.write(Data(("warning: " + message + "\n").utf8)) }

func jpegData(_ image: CGImage) -> Data? {
    let out = NSMutableData()
    guard let dest = CGImageDestinationCreateWithData(out, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
    CGImageDestinationAddImage(dest, image, [kCGImageDestinationLossyCompressionQuality: 0.85] as CFDictionary)
    return CGImageDestinationFinalize(dest) ? out as Data : nil
}

/// Private, bounded, numbered keyframe files in one flat directory. One caller at a time.
final class FrameSaver {
    let directory: String
    let maxBytes: Int, maxCount: Int, budget: Int
    private(set) var count = 0
    private(set) var total = 0
    private var last: SHA256.Digest?
    private var full = false
    private var oversizeWarned = false

    init(directory: String, maxBytes: Int = frameMaxBytes, maxCount: Int = frameMaxCount, budget: Int = frameBudgetBytes) {
        self.directory = directory; self.maxBytes = maxBytes; self.maxCount = maxCount; self.budget = budget
    }

    /// File name of the stored frame, or nil when unchanged, refused or capped.
    func save(_ image: CGImage) -> String? {
        if full { return nil }
        guard let data = jpegData(image) else { return nil }
        let digest = SHA256.hash(data: data)
        if let last, last == digest { return nil }
        if data.count > maxBytes {
            if !oversizeWarned { oversizeWarned = true; warn("a window image exceeds \(maxBytes) bytes; it was not saved") }
            return nil
        }
        if count >= maxCount || total + data.count > budget {
            full = true
            warn("keyframe storage limit reached; no more frames will be saved")
            return nil
        }
        guard let name = write(data) else {
            full = true
            warn("keyframes are off for the rest of this session")
            return nil
        }
        last = digest
        total += data.count
        return name
    }

    private func write(_ data: Data) -> String? {
        for _ in 0..<100 {
            count += 1
            let name = String(format: "frame-%06d.jpg", count)
            let final = directory + "/" + name
            var st = stat()
            if lstat(final, &st) == 0 { continue }  // never overwrite or follow: take the next number
            let temporary = directory + "/." + name + ".part"
            guard let fd = try? createExclusive(temporary) else { return nil }
            var offset = 0
            let ok: Bool = data.withUnsafeBytes { buf in
                while offset < buf.count {
                    let n = Darwin.write(fd, buf.baseAddress! + offset, buf.count - offset)
                    if n <= 0 { return false }
                    offset += n
                }
                return true
            }
            fsync(fd)
            close(fd)
            let linked = ok && link(temporary, final) == 0  // atomic; fails if the name appeared meanwhile
            let raced = errno == EEXIST
            unlink(temporary)
            if linked { return name }
            if ok && raced { continue }
            return nil
        }
        return nil
    }
}

// MARK: ScreenCaptureKit

@available(macOS 15, *)
final class Collector: NSObject, SCStreamOutput, SCStreamDelegate {
    let system: Track
    let microphone: Track?
    let systemQueue = DispatchQueue(label: "meeting.system")
    let microphoneQueue = DispatchQueue(label: "meeting.microphone")
    let screenQueue = DispatchQueue(label: "meeting.screen")
    let stopper: Stopper
    private let errorLock = NSLock()
    private var failure: String?
    var streamError: String? { errorLock.lock(); defer { errorLock.unlock() }; return failure }

    init(system: Track, microphone: Track?, stopper: Stopper) {
        self.system = system; self.microphone = microphone; self.stopper = stopper
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        switch type {
        case .audio: system.ingest(sb)          // delivered only on systemQueue
        case .microphone: microphone?.ingest(sb) // delivered only on microphoneQueue; absent with --no-microphone
        default: break                          // the minimal video stream is discarded
        }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        errorLock.lock(); failure = error.localizedDescription; errorLock.unlock()
        stopper.request("error")
    }
}

struct Choice {
    let window: CGWindowID, title: String, app: String, pid: pid_t
}

func listWindows() async throws -> [Choice] {
    guard CGPreflightScreenCaptureAccess() else {
        throw Failure("Screen Recording access is off. Enable it for Taset Neo (or the terminal for a source install) in System Settings, then reopen it.")
    }
    let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
    return content.windows.filter { $0.windowLayer == 0 && $0.isOnScreen && $0.owningApplication != nil }.compactMap {
        guard let owner = $0.owningApplication else { return nil }
        return Choice(window: $0.windowID, title: $0.title ?? "", app: owner.bundleIdentifier, pid: owner.processID)
    }
}

// The meeting stream has one selected window. Keep only its last successful OCR
// signature in memory; transient Vision failures must retry on the next sample.
struct WindowOCR {
    private var last: SHA256.Digest?

    mutating func read(_ image: CGImage, using recognize: (CGImage) -> String? = recognizeText) -> String? {
        guard let raw = image.dataProvider?.data else { return recognize(image) }
        var hash = SHA256()
        hash.update(data: Data("\(image.width)x\(image.height)/\(image.bytesPerRow)/\(image.bitmapInfo.rawValue):".utf8))
        hash.update(data: raw as Data)
        let signature = hash.finalize()
        guard signature != last, let text = recognize(image) else { return nil }
        last = signature
        return text
    }
}

func recognizeText(_ image: CGImage) -> String? {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .fast
    guard (try? VNImageRequestHandler(cgImage: image).perform([request])) != nil else { return nil }
    let lines = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }.filter { !$0.isEmpty }
    return String(lines.joined(separator: "\n").prefix(maxScreenText))
}

/// Tracks a session announces: the microphone is listed only when it was recorded.
func recordedTracks(_ withMicrophone: Bool) -> [String] { withMicrophone ? ["system", "microphone"] : ["system"] }

func finishedTracks(system: Any, microphone: Any?) -> [String: Any] {
    var tracks: [String: Any] = ["system": system]
    if let microphone { tracks["microphone"] = microphone }
    return tracks
}

@available(macOS 15, *)
func record(window id: CGWindowID, pid: pid_t, app: String, seconds: Int, directory: String,
                    saveFrames: Bool = false, withMicrophone: Bool = true) async throws {
    guard (1...maxSeconds).contains(seconds) else { throw Failure("SECONDS must be between 1 and \(maxSeconds).") }
    guard !app.isEmpty else { throw Failure("APP is required.") }
    try requirePrivateDirectory(directory)
    let frames = saveFrames ? FrameSaver(directory: directory) : nil
    guard CGPreflightScreenCaptureAccess() else {
        throw Failure("Screen Recording access is off. Enable it for Taset Neo (or the terminal for a source install) in System Settings, then reopen it.")
    }
    if withMicrophone {  // never even asked about the microphone when it was excluded
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: break
        case .notDetermined:
            guard await AVCaptureDevice.requestAccess(for: .audio) else { throw Failure("Microphone access was not granted.") }
        default: throw Failure("Microphone access is off. Enable it for Taset Neo (or the terminal for a source install) in System Settings, then reopen it.")
        }
    }

    let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
    guard let window = content.windows.first(where: {
        $0.windowID == id && $0.owningApplication?.processID == pid && $0.owningApplication?.bundleIdentifier == app
    }), let application = window.owningApplication else {
        throw Failure("The selected window is no longer available. Run `meeting list` again.")
    }
    let display = content.displays.max { a, b in
        a.frame.intersection(window.frame).width * a.frame.intersection(window.frame).height <
        b.frame.intersection(window.frame).width * b.frame.intersection(window.frame).height
    }
    guard let display else { throw Failure("No display is available.") }

    let maxSamples = (seconds + 5) * outputRate
    let system = try Track(name: "system", directory: directory, maxSamples: maxSamples)
    let microphone = withMicrophone ? try Track(name: "microphone", directory: directory, maxSamples: maxSamples) : nil
    let stopper = Stopper()
    let collector = Collector(system: system, microphone: microphone, stopper: stopper)

    let config = SCStreamConfiguration()
    config.capturesAudio = true
    config.excludesCurrentProcessAudio = true
    config.sampleRate = 48_000
    config.channelCount = 1
    config.captureMicrophone = withMicrophone
    config.width = 2
    config.height = 2
    config.minimumFrameInterval = CMTime(value: 1, timescale: 1)
    config.showsCursor = false
    let filter = SCContentFilter(display: display, including: [application], exceptingWindows: [])
    let stream = SCStream(filter: filter, configuration: config, delegate: collector)
    try stream.addStreamOutput(collector, type: .audio, sampleHandlerQueue: collector.systemQueue)
    if withMicrophone {
        try stream.addStreamOutput(collector, type: .microphone, sampleHandlerQueue: collector.microphoneQueue)
    }
    try stream.addStreamOutput(collector, type: .screen, sampleHandlerQueue: collector.screenQueue)

    let startedAt = isoNow()
    let t0 = hostSeconds()
    try await stream.startCapture()
    emit(["type": "ready", "started_at": startedAt, "sample_rate": outputRate, "max_seconds": seconds,
          "tracks": recordedTracks(withMicrophone)])

    let stdinThread = Thread {
        while let _ = readLine(strippingNewline: true) { break }  // newline or EOF both end the wait
        stopper.request("stdin")
    }
    stdinThread.start()

    let ocr = Task {
        var recognizer = WindowOCR()
        var last = ""
        while !Task.isCancelled && stopper.reason == nil {
            let capturedAt = isoNow()
            let at = hostSeconds()
            if let image = try? await SCScreenshotManager.captureImage(
                contentFilter: SCContentFilter(desktopIndependentWindow: window), configuration: {
                    let c = SCStreamConfiguration()
                    let scale = min(CGFloat(2), 2560 / max(1, window.frame.width, window.frame.height))
                    c.width = max(1, Int(window.frame.width * scale))
                    c.height = max(1, Int(window.frame.height * scale))
                    c.showsCursor = false
                    return c
                }()) {
                if let frames, stopper.reason == nil, let file = frames.save(image) {
                    emit(["type": "keyframe", "file": file, "captured_at": capturedAt])
                }
                if let text = recognizer.read(image), !text.isEmpty && text != last && stopper.reason == nil {
                    last = text
                    emit(["type": "screen", "text": text, "captured_at": capturedAt, "at_ms": ((at - t0) * 1000).rounded()])
                }
            }
            try? await Task.sleep(nanoseconds: UInt64(ocrInterval * 1_000_000_000))
        }
    }

    let deadline = t0 + Double(seconds)
    while stopper.reason == nil && hostSeconds() < deadline {
        try? await Task.sleep(nanoseconds: 100_000_000)
    }
    stopper.request("seconds")
    ocr.cancel()
    try? await stream.stopCapture()
    collector.systemQueue.sync {}
    collector.microphoneQueue.sync {}
    collector.screenQueue.sync {}
    let ended = hostSeconds()

    let sys = collector.systemQueue.sync { system.finish(sharedStart: t0) }
    let mic = collector.microphoneQueue.sync { microphone?.finish(sharedStart: t0) }
    let reason = collector.streamError == nil ? (stopper.reason ?? "seconds") : "error"
    let meta: [String: Any] = [
        "version": 1, "started_at": startedAt, "ended_at": isoNow(), "clock": "host time; offsets are ms from started_at",
        "duration_ms": ((ended - t0) * 1000).rounded(), "reason": reason, "sample_rate": outputRate,
        "app": app, "pid": Int(pid), "window": Int(id),
        "tracks": finishedTracks(system: describe(sys), microphone: withMicrophone ? describe(mic) : nil),
        "error": collector.streamError as Any? ?? NSNull(),
    ]
    let metaPath = directory + "/meeting.json"
    if let data = try? JSONSerialization.data(withJSONObject: meta, options: [.sortedKeys, .prettyPrinted]),
       let fd = try? createExclusive(metaPath) {
        _ = data.withUnsafeBytes { Darwin.write(fd, $0.baseAddress, data.count) }
        close(fd)
    }
    var finished = meta
    finished["type"] = "finished"
    finished["metadata"] = metaPath
    emit(finished)
    if collector.streamError != nil { exit(1) }
}

// MARK: selftest

func syntheticBuffer(channels: [[Float]], rate: Double, int16Interleaved: Bool, pts: Double) -> CMSampleBuffer? {
    let n = channels[0].count, ch = channels.count
    var asbd = AudioStreamBasicDescription(
        mSampleRate: rate, mFormatID: kAudioFormatLinearPCM,
        mFormatFlags: int16Interleaved ? (kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked)
                                       : (kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked | kAudioFormatFlagIsNonInterleaved),
        mBytesPerPacket: int16Interleaved ? UInt32(2 * ch) : 4, mFramesPerPacket: 1,
        mBytesPerFrame: int16Interleaved ? UInt32(2 * ch) : 4, mChannelsPerFrame: UInt32(ch),
        mBitsPerChannel: int16Interleaved ? 16 : 32, mReserved: 0)
    var format: CMAudioFormatDescription?
    guard CMAudioFormatDescriptionCreate(allocator: kCFAllocatorDefault, asbd: &asbd, layoutSize: 0, layout: nil,
                                         magicCookieSize: 0, magicCookie: nil, extensions: nil,
                                         formatDescriptionOut: &format) == noErr, let format else { return nil }
    var sb: CMSampleBuffer?
    guard CMAudioSampleBufferCreateWithPacketDescriptions(
        allocator: kCFAllocatorDefault, dataBuffer: nil, dataReady: false, makeDataReadyCallback: nil, refcon: nil,
        formatDescription: format, sampleCount: n, presentationTimeStamp: CMTime(seconds: pts, preferredTimescale: 48_000),
        packetDescriptions: nil, sampleBufferOut: &sb) == noErr, let sb else { return nil }
    let list = AudioBufferList.allocate(maximumBuffers: int16Interleaved ? 1 : ch)
    var storage: [UnsafeMutableRawPointer] = []
    defer { storage.forEach { $0.deallocate() }; free(list.unsafeMutablePointer) }
    if int16Interleaved {
        let p = UnsafeMutableRawPointer.allocate(byteCount: n * ch * 2, alignment: 16)
        storage.append(p)
        for i in 0..<n { for c in 0..<ch { p.storeBytes(of: Int16(max(-1, min(1, channels[c][i])) * 32767), toByteOffset: (i * ch + c) * 2, as: Int16.self) } }
        list[0] = AudioBuffer(mNumberChannels: UInt32(ch), mDataByteSize: UInt32(n * ch * 2), mData: p)
    } else {
        for c in 0..<ch {
            let p = UnsafeMutableRawPointer.allocate(byteCount: n * 4, alignment: 16)
            storage.append(p)
            for i in 0..<n { p.storeBytes(of: channels[c][i], toByteOffset: i * 4, as: Float.self) }
            list[c] = AudioBuffer(mNumberChannels: 1, mDataByteSize: UInt32(n * 4), mData: p)
        }
    }
    guard CMSampleBufferSetDataBufferFromAudioBufferList(
        sb, blockBufferAllocator: kCFAllocatorDefault, blockBufferMemoryAllocator: kCFAllocatorDefault, flags: 0,
        bufferList: list.unsafeMutablePointer) == noErr else { return nil }
    return sb
}

func runSelftest() -> Bool {
    var results: [[String: Any]] = []
    var ok = true
    func check(_ name: String, _ pass: Bool, _ detail: String = "") {
        results.append(["check": name, "ok": pass, "detail": detail])
        if !pass { ok = false }
    }
    func tone(_ seconds: Double, rate: Double, amp: Float = 0.5) -> [Float] {
        (0..<Int(seconds * rate)).map { amp * sinf(2 * .pi * 440 * Float($0) / Float(rate)) }
    }

    let base = NSTemporaryDirectory() + "meeting-selftest-" + UUID().uuidString
    mkdir(base, 0o700)
    defer { try? FileManager.default.removeItem(atPath: base) }

    // private directory rules
    check("private directory accepted", (try? requirePrivateDirectory(base)) != nil)
    let open755 = base + "-open"
    mkdir(open755, 0o755); chmod(open755, 0o755)
    check("group/world-readable directory refused", (try? requirePrivateDirectory(open755)) == nil)
    let link = base + "-link"
    symlink(base, link)
    check("symlinked directory refused", (try? requirePrivateDirectory(link)) == nil)
    try? FileManager.default.removeItem(atPath: open755)
    try? FileManager.default.removeItem(atPath: link)

    // resampler: 1 s of 48 kHz -> 16000 samples, tone preserved
    var resampler = Resampler(from: 48_000)
    var out: [Float] = []
    resampler.push(tone(1, rate: 48_000), into: &out)
    check("48k->16k sample count", abs(out.count - 16_000) <= 1, "\(out.count)")
    check("tone amplitude preserved", (out.map { abs($0) }.max() ?? 0) > 0.45, "\(out.map { abs($0) }.max() ?? 0)")

    // track pipeline through real CMSampleBuffers: system with a 0.5 s hole, microphone starting 250 ms later
    do {
        let t0 = 1000.0
        let system = try Track(name: "system", directory: base, maxSamples: 60 * outputRate)
        let microphone = try Track(name: "microphone", directory: base, maxSamples: 60 * outputRate)
        let half = tone(0.5, rate: 48_000)
        var bufferOK = true
        for (i, start) in [t0 + 0.1, t0 + 0.6, t0 + 1.6, t0 + 2.1].enumerated() {  // second->third leaves a 0.5 s hole
            guard let sb = syntheticBuffer(channels: [half], rate: 48_000, int16Interleaved: i % 2 == 1, pts: start) else { bufferOK = false; continue }
            system.ingest(sb)
        }
        for start in [t0 + 0.35, t0 + 0.85] {
            guard let sb = syntheticBuffer(channels: [tone(0.5, rate: 44_100), tone(0.5, rate: 44_100)], rate: 44_100,
                                           int16Interleaved: true, pts: start) else { bufferOK = false; continue }
            microphone.ingest(sb)
        }
        check("synthetic CMSampleBuffers built and decoded", bufferOK)
        let s = system.finish(sharedStart: t0), m = microphone.finish(sharedStart: t0)
        check("system offset", abs(s.offsetMs - 100) < 1, "\(s.offsetMs)")
        check("microphone offset", abs(m.offsetMs - 350) < 1, "\(m.offsetMs)")
        check("system gap filled with silence", abs(s.gapMs - 500) < 5 && abs(s.durationMs - 2500) < 5, "gap \(s.gapMs) dur \(s.durationMs)")
        check("microphone length (stereo int16 44.1k)", abs(m.durationMs - 1000) < 5, "\(m.durationMs)")
        check("tracks not silent", s.peak > 0.4 && m.peak > 0.4, "\(s.peak) \(m.peak)")
        // independent readback of the WAV the way a transcriber would open it
        let file = try AVAudioFile(forReading: URL(fileURLWithPath: s.path))
        check("system.wav readable as 16 kHz mono", file.processingFormat.sampleRate == 16_000 &&
              file.processingFormat.channelCount == 1 && file.length == Int64(s.samples), "\(file.length)")
        let mode = (try? FileManager.default.attributesOfItem(atPath: s.path)[.posixPermissions] as? Int) ?? 0
        check("track file mode 0600", mode == 0o600, String(mode, radix: 8))
        check("existing file never overwritten", (try? Track(name: "system", directory: base, maxSamples: 10)) == nil)
    } catch {
        check("track pipeline", false, error.localizedDescription)
    }

    // hard size bound
    if let capped = try? Track(name: "capped", directory: base, maxSamples: 8_000) {
        capped.feed(tone(2, rate: 16_000), rate: 16_000, pts: 5)
        check("sample limit enforced", capped.finish(sharedStart: 5).samples == 8_000)
    } else { check("sample limit enforced", false) }

    // keyframes: synthetic images through the real JPEG encoder and the real file rules
    func picture(_ shade: CGFloat) -> CGImage? {
        guard let ctx = CGContext(data: nil, width: 64, height: 48, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
        ctx.setFillColor(CGColor(red: shade, green: 1 - shade, blue: 0.5, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: 64, height: 48))
        ctx.setFillColor(CGColor(red: 0, green: 0, blue: 0, alpha: 1))
        ctx.fill(CGRect(x: 8, y: 8, width: 20 + shade * 20, height: 10))
        return ctx.makeImage()
    }
    let frameDir = base + "-frames"
    mkdir(frameDir, 0o700)
    defer { try? FileManager.default.removeItem(atPath: frameDir) }
    if let a = picture(0.2), let b = picture(0.8) {
        var recognizer = WindowOCR()
        var calls = 0
        func recognizeFixture(_ image: CGImage) -> String? {
            calls += 1
            return calls == 1 ? nil : "synthetic text"
        }
        _ = recognizer.read(a, using: recognizeFixture)
        _ = recognizer.read(a, using: recognizeFixture)
        _ = recognizer.read(a, using: recognizeFixture)
        _ = recognizer.read(b, using: recognizeFixture)
        check("OCR retries failures, skips identical pixels and reads changes", calls == 3)
        let saver = FrameSaver(directory: frameDir)
        let first = saver.save(a)
        check("keyframe saved with numbered name", first == "frame-000001.jpg", first ?? "nil")
        check("identical image not saved again", saver.save(a) == nil)
        check("changed image saved as next number", saver.save(b) == "frame-000002.jpg")
        let path = frameDir + "/frame-000001.jpg"
        let mode = (try? FileManager.default.attributesOfItem(atPath: path)[.posixPermissions] as? Int) ?? 0
        check("keyframe mode 0600", mode == 0o600, String(mode, radix: 8))
        let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil)
        let decoded = source.flatMap { CGImageSourceCreateImageAtIndex($0, 0, nil) }
        check("keyframe decodes as an image", decoded?.width == 64 && decoded?.height == 48)
        let names = (try? FileManager.default.contentsOfDirectory(atPath: frameDir).sorted()) ?? []
        check("only final frame files remain (no temp leftovers)", names == ["frame-000001.jpg", "frame-000002.jpg"], "\(names)")
        // an existing file or a planted symlink at the next number is never overwritten or followed
        let secret = base + "-secret"
        FileManager.default.createFile(atPath: secret, contents: Data("keep".utf8))
        symlink(secret, frameDir + "/frame-000003.jpg")
        let next = saver.save(picture(0.5)!)
        check("existing/symlink name skipped", next == "frame-000004.jpg", next ?? "nil")
        check("symlink target untouched", (try? String(contentsOfFile: secret, encoding: .utf8)) == "keep")
        try? FileManager.default.removeItem(atPath: secret)
        // caps: count and total storage
        let small = base + "-small"
        mkdir(small, 0o700)
        defer { try? FileManager.default.removeItem(atPath: small) }
        let capped = FrameSaver(directory: small, maxCount: 1)
        check("count cap lets one frame through", capped.save(a) != nil)
        check("count cap stops the next", capped.save(b) == nil && capped.count == 1)
        let tiny = base + "-tiny"
        mkdir(tiny, 0o700)
        defer { try? FileManager.default.removeItem(atPath: tiny) }
        check("size cap refuses oversize frame", FrameSaver(directory: tiny, maxBytes: 10).save(a) == nil &&
              ((try? FileManager.default.contentsOfDirectory(atPath: tiny)) ?? ["x"]).isEmpty)
        let budgeted = FrameSaver(directory: tiny, budget: 1)
        check("total budget enforced", budgeted.save(a) == nil && budgeted.total == 0)
    } else { check("synthetic images built", false) }

    // microphone exclusion: flags, announced tracks and the finished record never mention a microphone
    check("no flags accepted", recordFlags([]) == [])
    check("both flags accepted in either order", recordFlags(["--no-microphone", "--save-frames"]) == ["--save-frames", "--no-microphone"])
    check("unknown or repeated flag refused", recordFlags(["--mic"]) == nil && recordFlags(["--no-microphone", "--no-microphone"]) == nil)
    check("default announces both tracks", recordedTracks(true) == ["system", "microphone"])
    check("excluded microphone is not announced", recordedTracks(false) == ["system"])
    check("finished record omits an excluded microphone",
          Set(finishedTracks(system: "s", microphone: nil).keys) == ["system"] &&
          Set(finishedTracks(system: "s", microphone: "m").keys) == ["system", "microphone"])
    let silentBase = base + "-nomic"
    mkdir(silentBase, 0o700)
    defer { try? FileManager.default.removeItem(atPath: silentBase) }
    if let only = try? Track(name: "system", directory: silentBase, maxSamples: 10) {
        _ = only.finish(sharedStart: 0)
        let made = (try? FileManager.default.contentsOfDirectory(atPath: silentBase).sorted()) ?? []
        check("an output-only session writes no microphone file", made == ["system.wav"], "\(made)")
    } else { check("an output-only session writes no microphone file", false) }

    emit(["type": "selftest", "ok": ok, "checks": results])
    return ok
}

// MARK: main

/// The optional trailing flags of `record`, each at most once; nil when anything else follows.
func recordFlags(_ rest: [String]) -> Set<String>? {
    let known: Set<String> = ["--save-frames", "--no-microphone"]
    let flags = Set(rest)
    return flags.count == rest.count && flags.isSubset(of: known) ? flags : nil
}

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data(("Meeting capture failed: " + message + "\n").utf8))
    exit(1)
}

let args = Array(CommandLine.arguments.dropFirst())
guard #available(macOS 15, *) else { fail("Meeting capture requires macOS 15 or later.") }
do {
    switch args.first {
    case "list" where args.count == 1:
        let items = try await listWindows().map {
            ["window": Int($0.window), "title": $0.title, "app": $0.app, "pid": Int($0.pid)] as [String: Any]
        }
        let data = try JSONSerialization.data(withJSONObject: items, options: [.sortedKeys])
        FileHandle.standardOutput.write(data + Data([10]))
    case "record" where args.count >= 6 && recordFlags(Array(args.dropFirst(6))) != nil:
        let flags = recordFlags(Array(args.dropFirst(6))) ?? []
        guard let id = CGWindowID(args[1]), let pid = pid_t(args[2]), let seconds = Int(args[4]) else {
            fail("WINDOW_ID, PID and SECONDS must be integers.")
        }
        try await record(window: id, pid: pid, app: args[3], seconds: seconds, directory: args[5],
                         saveFrames: flags.contains("--save-frames"), withMicrophone: !flags.contains("--no-microphone"))
    case "selftest" where args.count == 1:
        exit(runSelftest() ? 0 : 1)
    default:
        fail("Usage: meeting list | meeting record WINDOW_ID PID APP SECONDS DIRECTORY [--save-frames] [--no-microphone] | meeting selftest")
    }
} catch {
    fail(error.localizedDescription)
}
