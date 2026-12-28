import Foundation

/// What the phone shows of one file. It lives only in memory.
enum ComputerFileContent: Equatable, Sendable {
    /// The lines of a text file. An empty file has no lines.
    case text(lines: [String], isCut: Bool)
    case picture(Data)
    case pictureTooLarge
    case binary

    init(kind: ComputerFilePart.Kind, data: Data, isCut: Bool) {
        switch kind {
        case .text: self = .text(lines: Self.lines(of: data), isCut: isCut)
        case .picture: self = isCut ? .pictureTooLarge : .picture(data)
        case .binary: self = .binary
        }
    }

    /// Splits bytes and not characters, because Swift reads `\r\n` as one character.
    private static func lines(of data: Data) -> [String] {
        var lines = data.split(separator: UInt8(ascii: "\n"), omittingEmptySubsequences: false)
        if lines.last?.isEmpty == true { lines.removeLast() }
        return lines.map { line in
            String(decoding: line.last == UInt8(ascii: "\r") ? line.dropLast() : line, as: UTF8.self)
        }
    }
}

enum ComputerFileFailure: Equatable, Sendable {
    case offline
    case locked(UnlockFailure)
    /// No phone may read this file.
    case isPrivate
    case notFound
    case unreadable
    case changed
    /// The computer does too many commands. The permission stays.
    case busy
    case other

    init(_ error: any Error) {
        self = switch error as? ComputerFileError {
        case .connectionLost: .offline
        case .locked(let reason): .locked(reason)
        case .refused("private"): .isPrivate
        case .refused("not_found"): .notFound
        case .refused("unreadable"): .unreadable
        case .refused("changed"): .changed
        case .refused("busy"): .busy
        case .refused, nil: .other
        }
    }

    /// The key of the text catalog.
    var textKey: String {
        switch self {
        case .offline: "mobile.computer_files.error.offline"
        case .locked(.cancelled): "mobile.computers.locked.text"
        case .locked(.noPasscode): "mobile.computers.locked.no_passcode"
        case .isPrivate: "mobile.computer_files.error.private"
        case .notFound: "mobile.computer_files.error.not_found"
        case .unreadable: "mobile.computer_files.error.unreadable"
        case .changed: "mobile.computer_files.error.changed"
        case .busy: "mobile.computer_files.error.busy"
        case .other: "mobile.computer_files.error.other"
        }
    }

    /// The key of the text on the button for another try.
    var tryAgainKey: String {
        if case .locked = self { "mobile.computers.locked.unlock" } else { "mobile.computer_files.try_again" }
    }
}
