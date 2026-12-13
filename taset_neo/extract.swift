import AVFoundation
import Foundation
import ImageIO
import Speech
import UniformTypeIdentifiers
import Vision

struct ExtractionError: Error, LocalizedError {
    let errorDescription: String?
    init(_ reason: String) { errorDescription = reason }
}

struct Span: Encodable {
    var text: String
    var start_ms: Int?
    var end_ms: Int?
    var bounds: [Double]?
}

struct Extraction: Encodable {
    let kind: String
    let spans: [Span]
}

func extractImage(_ url: URL) throws -> Extraction {
    guard let image = CGImageSourceCreateWithURL(url as CFURL, nil),
          CGImageSourceGetCount(image) == 1 else {
        throw ExtractionError("Select a single-frame image.")
    }
    guard let metadata = CGImageSourceCopyPropertiesAtIndex(image, 0, nil) as? [CFString: Any],
          let width = metadata[kCGImagePropertyPixelWidth] as? Int,
          let height = metadata[kCGImagePropertyPixelHeight] as? Int,
          width > 0, height > 0, width <= 60_000_000 / height else {
        throw ExtractionError("Image dimensions are unavailable or exceed 60 megapixels.")
    }
    let orientation = CGImagePropertyOrientation(rawValue: metadata[kCGImagePropertyOrientation] as? UInt32 ?? 1) ?? .up
    func recognize(_ quality: VNRequestTextRecognitionLevel) throws -> [VNRecognizedTextObservation] {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = quality
        request.usesLanguageCorrection = true
        try VNImageRequestHandler(url: url, orientation: orientation).perform([request])
        return request.results ?? []
    }
    let observations: [VNRecognizedTextObservation]
    do {
        observations = try recognize(.accurate)
    } catch {
        observations = try recognize(.fast)
    }
    let spans = observations.compactMap { observation -> Span? in
        guard let text = observation.topCandidates(1).first?.string, !text.isEmpty else { return nil }
        let rect = observation.boundingBox
        return Span(text: text, bounds: [rect.minX, 1 - rect.maxY, rect.width, rect.height])
    }
    return Extraction(kind: "image", spans: spans)
}

@available(macOS 26, *)
func transcribe(_ url: URL, video: Bool) async throws -> Extraction {
    let language = ProcessInfo.processInfo.environment["TASET_SPEECH_LOCALE"] ?? Locale.current.identifier
    let asset = AVURLAsset(url: url)
    guard !(try await asset.loadTracks(withMediaType: .audio)).isEmpty else {
        throw ExtractionError("Selected media contains no audio track.")
    }
    let duration = try await asset.load(.duration).seconds
    guard duration.isFinite, duration > 0, duration <= 7200 else {
        throw ExtractionError("Select media with a finite duration of at most two hours.")
    }
    // AVAudioFile requires an audio container. Stage only the selected movie's sound.
    let temp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    var audioURL = url
    defer { if video { try? FileManager.default.removeItem(at: temp) } }
    if video {
        try FileManager.default.createDirectory(at: temp, withIntermediateDirectories: false,
                                                attributes: [.posixPermissions: 0o700])
        guard let exporter = AVAssetExportSession(asset: asset, presetName: AVAssetExportPresetAppleM4A) else {
            throw ExtractionError("Cannot decode this movie's audio track.")
        }
        audioURL = temp.appendingPathComponent("sound.m4a")
        try await exporter.export(to: audioURL, as: .m4a)
    }
    let file = try AVAudioFile(forReading: audioURL)
    let requested = Locale(identifier: language)
    func matching(_ installed: [Locale]) -> Locale? {
        installed.first(where: { $0.identifier == requested.identifier }) ??
            installed.first(where: { $0.language == requested.language }) ??
            installed.first(where: { $0.language.languageCode == requested.language.languageCode })
    }
    let spans: [Span]
    if SpeechTranscriber.isAvailable, let locale = matching(await SpeechTranscriber.installedLocales) {
        spans = try await analyze(SpeechTranscriber(locale: locale, preset: .transcription), file, textOf: { $0.text })
    } else if let locale = matching(await DictationTranscriber.installedLocales) {
        spans = try await analyze(DictationTranscriber(locale: locale, preset: .longDictation), file, textOf: { $0.text })
    } else {
        throw ExtractionError("Local speech model unavailable for \(language). Install a supported Apple speech model or supply a transcript.")
    }
    return Extraction(kind: video ? "video" : "audio", spans: spans)
}

@available(macOS 26, *)
func analyze<M: SpeechModule>(_ transcriber: M, _ file: AVAudioFile,
                              textOf: (M.Result) -> AttributedString) async throws -> [Span] {
    let analyzer = SpeechAnalyzer(modules: [transcriber])
    try await analyzer.start(inputAudioFile: file, finishAfterFile: true)
    var spans: [Span] = []
    for try await result in transcriber.results where result.isFinal {
        let text = String(textOf(result).characters).trimmingCharacters(in: .whitespacesAndNewlines)
        if !text.isEmpty {
            spans.append(Span(text: text, start_ms: Int((result.range.start.seconds * 1000).rounded()),
                              end_ms: Int((result.range.end.seconds * 1000).rounded())))
        }
    }
    return spans
}

do {
    guard CommandLine.arguments.count == 2 else { throw ExtractionError("Usage: extract.swift FILE") }
    let url = URL(fileURLWithPath: CommandLine.arguments[1]).resolvingSymlinksInPath()
    let file = try url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
    guard file.isRegularFile == true, let bytes = file.fileSize, bytes > 0, bytes <= 1_000_000_000 else {
        throw ExtractionError("Select a nonempty regular file of at most 1 GB.")
    }
    let type = UTType(filenameExtension: url.pathExtension)
    let output: Extraction
    if type?.conforms(to: .image) == true {
        output = try extractImage(url)
    } else if #available(macOS 26, *), type?.conforms(to: .audiovisualContent) == true {
        output = try await transcribe(url, video: type?.conforms(to: .movie) == true)
    } else {
        throw ExtractionError("Unsupported media. Local speech extraction requires macOS 26 or later.")
    }
    FileHandle.standardOutput.write(try JSONEncoder().encode(output))
    FileHandle.standardOutput.write(Data([10]))
} catch {
    FileHandle.standardError.write(Data(("Media extraction failed: " + error.localizedDescription + "\n").utf8))
    exit(1)
}
