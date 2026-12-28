import Foundation

/// The limits of a file that comes from a computer. The computer has the same numbers.
enum ComputerFileLimits {
    static let textBytes = 1024 * 1024
    static let pictureBytes = 5 * 1024 * 1024
    static let searchResults = 100
}

/// A folder that the person approved for the phone. The phone never knows its path on the computer.
struct ComputerFileFolder: Identifiable, Equatable, Sendable {
    let id: String
    let name: String
}

struct ComputerFileEntry: Equatable, Sendable {
    let name: String
    let isFolder: Bool
}

struct ComputerFilePage: Equatable, Sendable {
    let entries: [ComputerFileEntry]
    /// Asks for the next page.
    let next: String?
}

struct ComputerFileMatches: Equatable, Sendable {
    /// Paths below the folder, with `/` between the names.
    let paths: [String]
    /// The computer can have more matches.
    let isCut: Bool
}

struct ComputerFilePart: Equatable, Sendable {
    enum Kind: Sendable { case text, picture, binary }

    let kind: Kind
    /// The size of the whole file on the computer.
    let size: Int
    /// All parts of one file have the same version.
    let version: String
    /// Text is UTF-8.
    let data: Data
    /// The offset of the next part.
    let next: Int?
    /// The phone does not get the whole file.
    let isCut: Bool
}

enum ComputerFileError: Error, Equatable {
    /// No answer came.
    case connectionLost
    /// The computer refused the command with this code.
    case refused(String)
    /// The person did not open the command key, so nothing was sent.
    case locked(UnlockFailure)
}

/// Sends the file commands to the computer. Each error is a `ComputerFileError`.
/// No command writes, and an implementation keeps no answer on the disk of the phone.
protocol ComputerFileReading: Sendable {
    /// An empty path is the approved folder.
    func list(_ folderID: String, path: String, after: String?) async throws -> ComputerFilePage
    func search(_ folderID: String, query: String) async throws -> ComputerFileMatches
    func read(_ folderID: String, path: String, offset: Int, version: String?) async throws -> ComputerFilePart
}
