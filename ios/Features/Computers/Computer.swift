import Foundation
import SkynetCore

/// A computer of the account, as the server knows it.
struct Computer: Identifiable, Equatable, Sendable {
    enum Platform: Sendable { case mac, windows }

    let id: String
    let name: String
    /// The server tells it only for a paired computer.
    let platform: Platform?
    let isPhoneControlOn: Bool
    let isOnline: Bool
    let lastSeen: Date?
}

/// What the phone keeps of a pairing.
struct SavedComputer: Codable, Equatable, Sendable {
    let id: String
    let name: String
    /// The public keys of the computer. Only the pairing module reads them.
    let keys: Data
}

/// One chat in the list of a computer.
struct ComputerChat: Identifiable, Equatable, Sendable {
    enum Mark: CaseIterable, Sendable { case working, needsYou, done, failed }

    let id: String
    let title: String
    /// Nil for a chat with no turn yet.
    let mark: Mark?
}

/// What the person compares with the computer.
struct PairingOffer: Equatable, Sendable {
    let computerName: String
    let digits: String
    /// The person must say that both screens show the same digits. A scanned code proves it already.
    var needsConfirmation = false
}

enum PairingFailure: Error, Equatable, Sendable {
    /// The person at the computer did not allow this phone.
    case refused
    case expired
    case usedCode
    case wrongCode
    /// The person said that the computer shows other digits.
    case digitsDiffer
    case noPasscode
    /// The pairing worked, but the phone could not keep it.
    case notSaved
    case relay(RelayFailure)

    init(_ error: any Error) {
        self =
            switch error {
            case let failure as PairingFailure: failure
            case RemoteControlError.badCode, RemoteControlError.badMAC: .wrongCode
            case RemoteControlError.used: .usedCode
            case RemoteControlError.expired: .expired
            case RemoteControlError.refused: .refused
            case RemoteControlError.digitsNotConfirmed: .digitsDiffer
            case RemoteControlError.tooManyTries: .relay(.limit)
            default: .relay(RelayFailure(error))
            }
    }
}
