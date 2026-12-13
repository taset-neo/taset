// Screen text for Taset's recording: the window in front, read once per call, never saved here.
//
//   window permissions                      {"screen": bool, "accessibility": bool}
//   window apps                             running apps with a window: [{"app", "name"}] (no permission needed)
//   window read [--only IDS] [--exclude IDS]
//       One reading of the front window, IDS comma-separated bundle identifiers (lower case):
//       {"app","title","capturedAt","lines":[{"text","bounds"}],"origin","url"}
//       {"skip": "excluded"}  the front app is excluded or not on the --only list (nothing was read)
//       null                  no readable window in front, or focus changed while reading
//       exit 3                neither Accessibility nor Screen Recording is allowed for Taset
//
// Accessibility comes first: it gives the app's real text (screen readers use the same API) and never
// needs a picture. Text recognition on a picture of that one window is the fallback, only when the
// app exposes almost no text and Screen Recording is allowed. Password fields are never read.
import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import ScreenCaptureKit
import Vision

struct Line: Encodable { let text: String; let bounds: [CGFloat] }
struct Frame: Encodable {
    let app: String, title: String, capturedAt: String, lines: [Line]
    let origin: String   // "accessibility" or "ocr"
    let url: String?     // the page address when the window shows a web page
}
struct Skip: Encodable { let skip: String }
struct App: Encodable { let app: String, name: String }
struct Permissions: Encodable { let screen: Bool, accessibility: Bool }

let maxDepth = 48, maxNodes = 6000, maxChars = 40000, maxSeconds = 2.0
let minAccessibleChars = 24   // below this, Accessibility found only chrome: try the picture instead

func output<T: Encodable>(_ item: T) throws {
    FileHandle.standardOutput.write(try JSONEncoder().encode(item))
    FileHandle.standardOutput.write(Data([10]))
}

func attr(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
}

func rect(_ element: AXUIElement) -> CGRect? {
    var p = CGPoint.zero, z = CGSize.zero
    guard let pv = attr(element, kAXPositionAttribute as String), CFGetTypeID(pv) == AXValueGetTypeID(),
          let sv = attr(element, kAXSizeAttribute as String), CFGetTypeID(sv) == AXValueGetTypeID(),
          AXValueGetValue(pv as! AXValue, .cgPoint, &p), AXValueGetValue(sv as! AXValue, .cgSize, &z) else { return nil }
    return CGRect(origin: p, size: z)
}

/// The address of the first web page inside a window.
func pageURL(_ root: AXUIElement) -> String? {
    var stack: [(AXUIElement, Int)] = [(root, 0)], nodes = 0
    while let (element, depth) = stack.popLast() {
        nodes += 1
        if nodes > 600 { return nil }
        if (attr(element, kAXRoleAttribute as String) as? String) == "AXWebArea", let value = attr(element, "AXURL") {
            if CFGetTypeID(value) == CFURLGetTypeID() { return (value as! URL).absoluteString }
            if let text = value as? String { return text }
        }
        if depth < 12, let kids = attr(element, kAXChildrenAttribute as String) as? [AXUIElement] {
            for kid in kids.prefix(80).reversed() { stack.append((kid, depth + 1)) }
        }
    }
    return nil
}

func isSecure(_ element: AXUIElement) -> Bool {
    let role = attr(element, kAXRoleAttribute as String) as? String ?? ""
    let subrole = attr(element, kAXSubroleAttribute as String) as? String ?? ""
    let description = (attr(element, kAXRoleDescriptionAttribute as String) as? String ?? "").lowercased()
    if role == "AXSecureTextField" || subrole == "AXSecureTextField" { return true }
    if description.contains("secure") || description.contains("password") { return true }
    return (attr(element, "AXProtectedContent") as? Bool) == true
}

/// Controls whose labels are interface, not content: their text is skipped, their children are still read.
let controlRoles: Set<String> = ["AXButton", "AXMenuButton", "AXMenuItem", "AXMenuBarItem", "AXMenuBar", "AXMenu",
                                 "AXPopUpButton", "AXCheckBox", "AXRadioButton", "AXDisclosureTriangle", "AXImage",
                                 "AXScrollBar", "AXSlider", "AXIncrementor", "AXValueIndicator", "AXToolbar",
                                 "AXTabGroup", "AXSplitter", "AXGrowArea", "AXBusyIndicator", "AXProgressIndicator"]

/// Electron apps (Slack, VS Code, Claude, Notion…) build their text tree only for assistive apps that
/// ask. Setting this is what screen readers do; other apps ignore it.
func askForTextTree(_ pid: pid_t) {
    AXUIElementSetAttributeValue(AXUIElementCreateApplication(pid), "AXManualAccessibility" as CFString, kCFBooleanTrue)
}

func accessibleLines(_ root: AXUIElement, frame: CGRect) -> [Line] {
    guard frame.width > 0, frame.height > 0 else { return [] }
    var lines: [Line] = [], seen = Set<String>(), nodes = 0, chars = 0
    let deadline = Date().addingTimeInterval(maxSeconds)
    var stack: [(AXUIElement, Int)] = [(root, 0)]
    while let (element, depth) = stack.popLast() {
        if nodes >= maxNodes || chars >= maxChars || Date() > deadline { break }
        nodes += 1
        if isSecure(element) { continue }   // the field and everything below it
        var box = [CGFloat](repeating: 0, count: 4)
        if let r = rect(element) {
            box = [(r.minX - frame.minX) / frame.width, (r.minY - frame.minY) / frame.height,
                   r.width / frame.width, r.height / frame.height]
        }
        let role = attr(element, kAXRoleAttribute as String) as? String ?? ""
        let names = controlRoles.contains(role) ? [] : [kAXValueAttribute, kAXTitleAttribute, kAXDescriptionAttribute]
        for name in names {
            guard let text = (attr(element, name as String) as? String)?
                .trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else { continue }
            if name == kAXDescriptionAttribute && text.count < 25 { break }   // icon labels ("Share", "More")
            let clipped = String(text.prefix(2000))
            if seen.insert(clipped).inserted {
                lines.append(Line(text: clipped, bounds: box))
                chars += clipped.count
            }
            break
        }
        if depth < maxDepth, let kids = attr(element, kAXChildrenAttribute as String) as? [AXUIElement] {
            for kid in kids.prefix(300).reversed() { stack.append((kid, depth + 1)) }
        }
    }
    return lines
}

/// The on-screen window of `pid` that is in front of all its other windows.
func frontWindowID(_ pid: pid_t) -> CGWindowID? {
    guard let rows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
            as? [[String: Any]] else { return nil }
    let front = rows.first { ($0[kCGWindowLayer as String] as? Int) == 0 && ($0[kCGWindowOwnerPID as String] as? Int32) == pid }
    return front?[kCGWindowNumber as String] as? CGWindowID
}

@available(macOS 14, *)
func recognizedLines(_ pid: pid_t) async throws -> (title: String, lines: [Line])? {
    guard let id = frontWindowID(pid) else { return nil }
    let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
    guard let window = content.windows.first(where: { $0.windowID == id && $0.owningApplication?.processID == pid })
    else { return nil }
    let filter = SCContentFilter(desktopIndependentWindow: window)
    let config = SCStreamConfiguration()
    let scale = min(CGFloat(filter.pointPixelScale), 2560 / max(1, window.frame.width, window.frame.height))
    config.width = max(1, Int(window.frame.width * scale))
    config.height = max(1, Int(window.frame.height * scale))
    config.showsCursor = false
    config.ignoreShadowsSingleWindow = true
    let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .fast
    try VNImageRequestHandler(cgImage: image).perform([request])
    let lines = (request.results ?? []).compactMap { observation -> Line? in
        guard let text = observation.topCandidates(1).first?.string, !text.isEmpty else { return nil }
        let b = observation.boundingBox
        return Line(text: text, bounds: [b.minX, 1 - b.maxY, b.width, b.height])
    }
    return (window.title ?? "", lines)
}

func ids(_ args: [String], _ flag: String) -> Set<String>? {
    guard let i = args.firstIndex(of: flag), i + 1 < args.count else { return nil }
    return Set(args[i + 1].lowercased().split(separator: ",").map(String.init).filter { !$0.isEmpty })
}

@available(macOS 14, *)
func read(_ args: [String]) async throws {
    let accessibility = AXIsProcessTrusted(), screen = CGPreflightScreenCaptureAccess()
    guard accessibility || screen else {
        FileHandle.standardError.write(Data("no_permission: allow Taset Neo in System Settings, Privacy & Security, Accessibility (Device Control and Data Access on newer macOS).\n".utf8))
        exit(3)
    }
    guard let owner = NSWorkspace.shared.frontmostApplication, let app = owner.bundleIdentifier else {
        try output(Optional<Frame>.none); return
    }
    let key = app.lowercased()
    if ids(args, "--exclude")?.contains(key) == true || ids(args, "--only").map({ !$0.contains(key) }) == true {
        try output(Skip(skip: "excluded")); return
    }
    let pid = owner.processIdentifier
    let acquired = ISO8601DateFormatter().string(from: Date())
    var title = "", lines: [Line] = [], origin = "accessibility", url: String? = nil
    if accessibility {
        askForTextTree(pid)
        let element = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(element, 0.5)
        if let focused = attr(element, kAXFocusedWindowAttribute as String), CFGetTypeID(focused) == AXUIElementGetTypeID() {
            let window = focused as! AXUIElement
            title = attr(window, kAXTitleAttribute as String) as? String ?? ""
            url = pageURL(window)
            lines = accessibleLines(window, frame: rect(window) ?? .zero)
        }
    }
    if screen && lines.reduce(0, { $0 + $1.text.count }) < minAccessibleChars,
       let picture = try await recognizedLines(pid) {
        (lines, origin) = (picture.lines, "ocr")
        if title.isEmpty { title = picture.title }
    }
    // Still the same app in front after reading, or nothing is kept.
    guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid, !(title.isEmpty && lines.isEmpty) else {
        try output(Optional<Frame>.none); return
    }
    try output(Frame(app: app, title: title, capturedAt: acquired, lines: lines, origin: origin, url: url))
}

@available(macOS 14, *)
func main() async throws {
    let args = Array(CommandLine.arguments.dropFirst())
    switch args.first {
    case "permissions":
        try output(Permissions(screen: CGPreflightScreenCaptureAccess(), accessibility: AXIsProcessTrusted()))
    case "apps":
        try output(NSWorkspace.shared.runningApplications
            .filter { $0.activationPolicy == .regular && $0.bundleIdentifier != nil }
            .map { App(app: $0.bundleIdentifier!, name: $0.localizedName ?? $0.bundleIdentifier!) })
    case "read":
        try await read(Array(args.dropFirst()))
    default:
        FileHandle.standardError.write(Data("usage: window permissions | apps | read [--only IDS] [--exclude IDS]\n".utf8))
        exit(2)
    }
}

if #available(macOS 14, *) {
    do { try await main() } catch {
        FileHandle.standardError.write(Data("Window reading failed: \(error.localizedDescription)\n".utf8))
        exit(1)
    }
} else {
    FileHandle.standardError.write(Data("Taset's screen reading requires macOS 14 or later.\n".utf8))
    exit(1)
}
