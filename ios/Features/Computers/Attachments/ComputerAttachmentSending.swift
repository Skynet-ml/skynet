import Foundation

/// The limits of a file that goes to a computer. The computer checks the same numbers again.
enum ComputerAttachmentLimits {
    static let filesPerMessage = 10
    static let fileBytes = 20 * 1024 * 1024
    /// The chat on the computer takes no larger image, because a model cannot read it.
    static let imageBytes = 3 * 1024 * 1024
    static let partBytes = 128 * 1024
    /// The computer deletes a file that no message used for this time.
    static let unusedLifetime = Duration.seconds(24 * 60 * 60)
}

/// A file in the temporary folder of the app. The uploads own it and delete it.
struct ComputerAttachmentFile: Equatable, Sendable {
    var url: URL
    var name: String
    var type: String

    /// An SVG is text: the computer stores it as it is, and the phone cannot turn it into a JPEG.
    var isImage: Bool { type.hasPrefix("image/") && type != "image/svg+xml" }
}

struct ComputerAttachmentOffer: Equatable, Sendable {
    let name: String
    let type: String
    let size: Int
    /// Base64url, as the protocol has it.
    let sha256: String
}

struct ComputerAttachmentTransfer: Equatable, Sendable {
    let id: String
    let nextPart: Int
}

enum ComputerAttachmentError: Error, Equatable {
    /// The phone does not reach the computer. It says when it does again.
    case connectionLost
    /// No answer came, but the connection can still be there. The computer may have the command or not.
    case answerLost
    /// The computer refused the command with this code.
    case refused(String)
    /// The person did not open the command key, so nothing was sent.
    case locked(UnlockFailure)
}

/// Sends the attachment commands to the computer. Each error is a `ComputerAttachmentError`.
protocol ComputerAttachmentSending: Sendable {
    /// Opens a transfer. The same offer again continues the open transfer.
    func begin(_ offer: ComputerAttachmentOffer) async throws -> ComputerAttachmentTransfer
    func part(_ transferID: String, index: Int, data: Data) async throws
    /// Returns the media id. The same end again returns the same id.
    func end(_ transferID: String) async throws -> String
    func cancel(_ transferID: String) async throws
    /// False when the computer does not say it.
    func modelSeesNoImages() async -> Bool
}

/// Makes a picked image safe to send: a JPEG in place of HEIC, no location, at most `maxBytes`.
/// The result is a new file.
protocol ComputerPhotoPreparing: Sendable {
    func prepare(_ file: ComputerAttachmentFile, maxBytes: Int) async throws -> ComputerAttachmentFile
}
