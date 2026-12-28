import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The limits of the files of a message. The server checks the same numbers (`chat_media.py`).
public enum ChatFileLimit {
    public static let filesPerMessage = 20
    public static let bytes = 20 * 1024 * 1024
    /// The server refuses a larger image, because a model provider does.
    public static let imageBytes = 3 * 1024 * 1024
    /// The images of one message that the model sees. It gets the ones after this only as names.
    public static let modelImageBytes = 12 * 1024 * 1024

    static func bytes(_ kind: ChatFile.Kind) -> Int { kind == .image ? imageBytes : bytes }
}

/// The rule for a photo before it becomes a `ChatFile`. Each format can hold a location, so no photo goes up with
/// the bytes that the person picked. A GIF can move, so it stays a GIF: `gifWithoutMetadata` copies it. The app
/// writes each other photo again as a JPEG, because only Apple's systems have the code for it. That JPEG has only
/// the pixels, and only the first picture of a photo that moves.
public enum ChatPhotoRule {
    /// One try to write the photo: its longest side in pixels, and the JPEG quality from 0 to 1.
    public struct Step: Sendable, Equatable {
        public let longestSide: Int
        public let quality: Double
    }

    /// The tries for a photo, best first. A photo never gets larger than it is.
    static func steps(longestSide: Int) -> [Step] {
        let tries: [(Int, Double)] = [(3072, 0.85), (3072, 0.7), (2048, 0.8), (2048, 0.6), (1536, 0.6), (1024, 0.5)]
        var steps: [Step] = []
        for (side, quality) in tries {
            let step = Step(longestSide: min(side, longestSide), quality: quality)
            // A small photo has the same size in each try, so only a lower quality makes it smaller.
            if let last = steps.last, last.longestSide == step.longestSide, last.quality <= quality { continue }
            steps.append(step)
        }
        return steps
    }

    /// The first try that the server takes. Nil when none fits or the photo cannot be written.
    public static func firstThatFits(longestSide: Int, write: (Step) -> Data?) -> Data? {
        for step in steps(longestSide: longestSide) {
            guard let data = write(step) else { return nil }
            if data.count <= ChatFileLimit.imageBytes { return data }
        }
        return nil
    }

    /// Whether the server takes the bytes as an image. It refuses HEIC.
    static func isServerImage(_ data: Data) -> Bool {
        let head = [UInt8](data.prefix(12))
        return head.starts(with: [0xFF, 0xD8, 0xFF]) || head.starts(with: [0x89, 0x50, 0x4E, 0x47])
            || head.starts(with: Array("GIF8".utf8))
            || (head.starts(with: Array("RIFF".utf8)) && head.suffix(4) == Array("WEBP".utf8)[...])
    }
}

/// The one name of a file: the draft shows it, and the file goes to the server under it. No two files of a draft
/// have the same one, because the person and the model know a file only by its name.
///
/// It cleans a name as the server does (`_safe_filename` in `chat_media.py`), so the server changes nothing in it.
enum ChatFileName {
    /// The bytes that the server keeps. It would cut the number and the ending of a longer name.
    private static let longest = 200
    /// A longer one is no ending, and it would leave no place for the name.
    private static let longestEnding = 20

    /// - Parameters:
    ///   - data: The bytes that go to the server; nil while the app still reads the file.
    ///   - names: The names of the other files of the draft.
    static func make(_ name: String, _ kind: ChatFile.Kind, _ data: Data? = nil, beside names: [String]) -> String {
        let (stem, first) = split(clean(name))
        var ending = first
        if kind == .image { ending = imageEnding(data) ?? (ending.lowercased() == "gif" ? "gif" : "jpg") }
        if !ending.isEmpty { ending = ".\(ending)" }
        let used = Set(names.map { $0.lowercased() })
        var (result, number) = (join(stem, ending), 1)
        while used.contains(result.lowercased()) {
            number += 1
            result = join(stem, "-\(number)\(ending)")
        }
        return result
    }

    private static func clean(_ name: String) -> String {
        let path = name.precomposedStringWithCanonicalMapping.replacingOccurrences(of: "\\", with: "/")
        let last = path.components(separatedBy: "/").last ?? ""
        var kept = String.UnicodeScalarView()
        kept.append(contentsOf: last.unicodeScalars.filter { $0.value >= 0x20 && $0.value != 0x7F && $0 != "\"" })
        let name = String(kept).trimmingCharacters(in: .whitespacesAndNewlines)
        // The server keeps a name of dots, but it names no file.
        return name.allSatisfy { $0 == "." } ? "file" : name
    }

    /// A name such as `.env` has no ending.
    private static func split(_ name: String) -> (stem: String, ending: String) {
        guard let dot = name.lastIndex(of: "."), dot != name.startIndex else { return (name, "") }
        let ending = name[name.index(after: dot)...]
        guard !ending.isEmpty, ending.utf8.count <= longestEnding, !ending.contains(where: \.isWhitespace) else {
            return (name, "")
        }
        return (String(name[..<dot]), String(ending))
    }

    private static func join(_ stem: String, _ end: String) -> String {
        var stem = stem
        while !stem.isEmpty, stem.utf8.count + end.utf8.count > longest { stem.removeLast() }
        // The cut can leave a space at the end.
        return (stem + end).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Nil when the server does not take the bytes as an image.
    private static func imageEnding(_ data: Data?) -> String? {
        guard let data, ChatPhotoRule.isServerImage(data) else { return nil }
        switch data.first {
        case 0xFF: return "jpg"
        case 0x89: return "png"
        case 0x47: return "gif"
        default: return "webp"
        }
    }
}

/// Names the photos of a draft, because the photo picker gives no names. A number never comes back, also not after
/// its photo is removed: the person and the model know a photo only by its name.
public struct ChatPhotoNames: Sendable {
    private var last = 0

    public init() {}

    /// The next name, with no ending. `names` are the files that the draft has now.
    public mutating func next(beside names: [String]) -> String {
        let used = names.map { ($0 as NSString).deletingPathExtension.lowercased() }
        repeat { last += 1 } while used.contains("photo-\(last)")
        return "photo-\(last)"
    }
}

/// A file that the person picked, with its bytes.
public struct ChatFile: Sendable {
    public enum Kind: String, Sendable {
        case image, audio, video
        /// Any other file. The agent reads it with commands.
        case document
    }

    public var name: String
    public var kind: Kind
    public var data: Data

    public init(name: String, kind: Kind, data: Data) {
        self.name = name
        self.kind = kind
        self.data = data
    }
}

/// A file of the draft.
public struct ChatDraftFile: Sendable, Equatable, Identifiable {
    public enum Problem: Error, Equatable {
        case tooLarge(limit: Int)
        case unsupported
        /// The person's storage on the server is full.
        case storageFull
        /// The upload did not work. It can go again.
        case failed(ChatFailure)
    }

    public enum Status: Sendable, Equatable {
        case uploading
        case ready
        case failed(Problem)
    }

    public let id: UUID
    /// The name on the server too.
    public internal(set) var name: String
    public let kind: ChatFile.Kind
    /// 0 while the app still reads the file.
    public internal(set) var byteCount = 0
    public internal(set) var status = Status.uploading
    var stored: ChatStoredFile?

    public var canRetry: Bool { if case .failed(.failed) = status { true } else { false } }
}

struct ChatStoredFile: Sendable, Equatable {
    var id: String
    var name: String
}

extension ChatClient {
    /// Store one file. A second upload of the same file costs nothing: the server drops files that no message has.
    func upload(_ file: ChatFile) async throws -> ChatStoredFile {
        let mark = "skynet-\(UUID().uuidString)"
        // A quote or a line end in the header could start another part. The exact name goes as a field.
        let safe = file.name.replacingOccurrences(of: "[\"\\\\\\r\\n]", with: "_", options: .regularExpression)
        var body = Data()
        func add(_ header: String, _ value: Data) {
            body.append(Data("--\(mark)\r\nContent-Disposition: form-data; \(header)\r\n\r\n".utf8))
            body.append(value)
            body.append(Data("\r\n".utf8))
        }
        if file.kind == .document { add("name=\"original\"", Data("true".utf8)) }
        add("name=\"name\"", Data(file.name.utf8))
        // The server finds the type from the bytes; it reads this one only to tell audio from video.
        let type = file.kind == .audio ? "audio/mp4" : "application/octet-stream"
        add("name=\"file\"; filename=\"\(safe)\"\r\nContent-Type: \(type)", file.data)
        body.append(Data("--\(mark)--\r\n".utf8))

        var request = try request("/agent/media")
        request.httpMethod = "POST"
        // The answer to 20 MB on a slow network takes longer than the one to a short call.
        request.timeoutInterval = 300
        request.setValue("multipart/form-data; boundary=\(mark)", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        let answer = try await answer(request)
        guard let id = answer["id"]?.string, let name = answer["name"]?.string else { throw ChatFailure.unreadable }
        // The server takes a PDF or an Office file from any upload, but a message cannot show it as a photo.
        if file.kind != .document, answer["kind"]?.string == "document" {
            try? await deleteFile(id)
            throw ChatFailure.refused(status: 415, code: nil)
        }
        return ChatStoredFile(id: id, name: name)
    }

    func deleteFile(_ id: String) async throws {
        var request = try request("/agent/media/\(id)")
        request.httpMethod = "DELETE"
        _ = try await answer(request)
    }
}
