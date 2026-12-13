// Install from the disk image without exposing a second launchable app bundle.
import AppKit
import Darwin
import Foundation

let fm = FileManager.default
let id = "dev.taset.neo"
let appName = "Taset Neo.app"
struct Failure: LocalizedError {
    var errorDescription: String?
    init(_ message: String) { errorDescription = message }
}

func run(_ tool: String, _ args: [String]) throws {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: tool)
    process.arguments = args
    try process.run()
    process.waitUntilExit()
    guard process.terminationStatus == 0 else { throw Failure("\(tool) failed (\(process.terminationStatus)).") }
}

func checkBundle(_ url: URL) throws {
    guard (try url.resourceValues(forKeys: [.isSymbolicLinkKey])).isSymbolicLink == false,
          Bundle(url: url)?.bundleIdentifier == id else {
        throw Failure("Unexpected application at \(url.path)")
    }
}

// Each backup is a whole copy of the app. Keep the two newest; older ones only fill the disk.
func prune(_ root: URL, keep: Int = 2) {
    let keys: [URLResourceKey] = [.creationDateKey, .isDirectoryKey, .isSymbolicLinkKey]
    guard let entries = try? fm.contentsOfDirectory(at: root, includingPropertiesForKeys: keys) else { return }
    let folders = entries.compactMap { url -> (URL, Date)? in
        guard let v = try? url.resourceValues(forKeys: Set(keys)), v.isDirectory == true, v.isSymbolicLink != true,
              UUID(uuidString: url.lastPathComponent) != nil, let made = v.creationDate else { return nil }
        return (url, made)
    }.sorted { $0.1 > $1.1 }
    for (url, _) in folders.dropFirst(keep) { try? fm.removeItem(at: url) }
}

func install() throws {
    let image = URL(fileURLWithPath: CommandLine.arguments[0]).deletingLastPathComponent()
    let applications = URL(fileURLWithPath: CommandLine.arguments.dropFirst().first ?? "/Applications")
    let target = applications.appendingPathComponent(appName)
    let lock = open(applications.appendingPathComponent(".taset-install.lock").path, O_CREAT | O_RDWR | O_NOFOLLOW, 0o600)
    guard lock >= 0 else { throw Failure("Write access to \(applications.path) is required.") }
    defer { close(lock) }
    guard flock(lock, LOCK_EX | LOCK_NB) == 0 else { throw Failure("Another Taset installation is running.") }
    let running = NSRunningApplication.runningApplications(withBundleIdentifier: id)
    guard !running.contains(where: { $0.bundleURL?.standardizedFileURL.path == target.standardizedFileURL.path }) else {
        throw Failure("Quit Taset Neo, then open the installer again.")
    }
    let stage = applications.appendingPathComponent(".taset-\(UUID().uuidString).noindex")
    try fm.createDirectory(at: stage, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
    defer { try? fm.removeItem(at: stage) }
    try run("/usr/bin/ditto", ["-x", "-k", image.appendingPathComponent("Taset Neo.zip").path, stage.path])
    let incoming = stage.appendingPathComponent(appName)
    try checkBundle(incoming)
    try run("/usr/bin/codesign", ["--verify", "--deep", "--strict", incoming.path])
    if fm.fileExists(atPath: target.path) {
        try checkBundle(target)
        let backupRoot = try ProcessInfo.processInfo.environment["TASET_INSTALLER_BACKUPS"].map { URL(fileURLWithPath: $0) }
            ?? fm.url(for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true)
                .appendingPathComponent("Taset Neo/Installer Backups")
        let backups = backupRoot.appendingPathComponent(UUID().uuidString)
        try fm.createDirectory(at: backups, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let archive = backups.appendingPathComponent("Taset Neo.zip")
        try run("/usr/bin/ditto", ["-c", "-k", "--sequesterRsrc", "--keepParent", target.path, archive.path])
        try run("/usr/bin/unzip", ["-tqq", archive.path])
        guard renamex_np(incoming.path, target.path, UInt32(RENAME_SWAP)) == 0 else {
            throw Failure("Could not replace the installed app: \(String(cString: strerror(errno)))")
        }
        print("Previous version saved at \(archive.path)")
        prune(backupRoot)
    } else {
        try fm.moveItem(at: incoming, to: target)
    }
    print("Installed \(target.path)")
}

do { try install() } catch {
    FileHandle.standardError.write(Data("\(error.localizedDescription)\n".utf8))
    exit(1)
}
