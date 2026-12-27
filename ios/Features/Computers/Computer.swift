import Foundation
import SkynetCore

/// A computer of the account, as the server knows it.
struct Computer: Identifiable, Equatable, Sendable {
    enum Platform: Sendable { case mac, windows }

    let id: String
    let name: String
    let platform: Platform
    let isPhoneControlOn: Bool
    let isOnline: Bool
    let lastSeen: Date?
}

/// What the phone keeps of a pairing.
struct PairedComputer: Codable, Equatable, Sendable {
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
    let mark: Mark
}

/// What the person compares with the computer.
struct PairingOffer: Equatable, Sendable {
    let computerName: String
    let digits: String
}

enum PairingFailure: Error, Equatable, Sendable {
    /// The person at the computer did not allow this phone.
    case refused
    case expired
    case usedCode
    case wrongCode
    /// The pairing worked, but the phone could not keep it.
    case notSaved
    case relay(RelayFailure)

    init(_ error: any Error) {
        self = error as? PairingFailure ?? .relay(error as? RelayFailure ?? .unreachable)
    }
}
