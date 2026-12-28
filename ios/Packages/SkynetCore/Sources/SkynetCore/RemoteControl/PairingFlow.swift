import Foundation

/// Pairs this phone with a computer through the server.
public struct PairingFlow: Sendable {
    /// What the person compares with the computer.
    public struct Offer: Equatable, Sendable {
        public let computerID: String
        public let digits: String
        /// A typed code does not name the computer, so the person must say that the digits are the same.
        public let needsConfirmation: Bool
    }

    /// A computer that shows a code is connected, so its offer comes at once. So do its digits after the answer.
    static let offerTimeout = Duration.seconds(30)

    private let server: RemoteControlServer
    private let makePairing: @Sendable (PairingCode) throws -> PhonePairing
    private let sleep: @Sendable (Duration) async throws -> Void

    /// - Parameter account: The account that is signed in on this phone.
    public init(
        server: RemoteControlServer, account: String, phoneName: String, deviceKey: Data, commandKey: Data
    ) {
        self.init(server: server) { code in
            try PhonePairing(
                code: code, account: account, phoneName: phoneName, deviceKey: deviceKey, commandKey: commandKey)
        }
    }

    init(
        server: RemoteControlServer,
        sleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) },
        makePairing: @escaping @Sendable (PairingCode) throws -> PhonePairing
    ) {
        self.server = server
        self.sleep = sleep
        self.makePairing = makePairing
    }

    /// Runs until the person at the computer answers. The caller sets the time limit and cancels the task.
    ///
    /// Errors are `RemoteControlError` and `RelayFailure`.
    /// - Parameters:
    ///   - willAsk: Gets the id of the computer before the request goes out. From then on the computer can allow
    ///     this phone, also when no answer comes back.
    ///   - compare: Shows the digits. For an offer that needs it, it returns the answer of the person.
    public func run(
        code text: String, willAsk: @escaping @Sendable (_ computerID: String) async -> Void = { _ in },
        compare: @escaping @Sendable (Offer) async throws -> Bool?
    ) async throws -> PairedComputer {
        let code = try text.hasPrefix("skynet-pair:") ? PairingCode(scanned: text) : PairingCode(typed: text)
        let (offers, found) = AsyncStream.makeStream(of: Void.self)
        let (reveals, revealed) = AsyncStream.makeStream(of: Void.self)
        return try await withThrowingTaskGroup(of: PairedComputer?.self) { group in
            defer { group.cancelAll() }
            group.addTask {
                try await pair(code) { offer in
                    revealed.yield()
                    return try await compare(offer)
                } willAsk: { computerID in
                    found.yield()
                    await willAsk(computerID)
                }
            }
            group.addTask {
                try await sleep(Self.offerTimeout)
                found.finish()
                // The stream keeps an offer that came before.
                guard await offers.first(where: { true }) != nil else {
                    try Task.checkCancellation()
                    throw code.computerID == nil ? RemoteControlError.badCode : .expired
                }
                // The computer can stop, or refuse the request and send nothing.
                try await sleep(Self.offerTimeout)
                revealed.finish()
                for await _ in reveals { return nil }
                try Task.checkCancellation()
                throw RemoteControlError.expired
            }
            while let result = try await group.next() {
                if let result { return result }
            }
            throw CancellationError()
        }
    }

    private func pair(
        _ code: PairingCode, compare: @Sendable (Offer) async throws -> Bool?,
        willAsk: @Sendable (String) async -> Void
    ) async throws -> PairedComputer {
        var asked: (pairing: PhonePairing, computerID: String)?
        var confirmed: Bool?
        var isCompared = false
        var lastEventID: String?
        while true {
            do {
                for try await message in try await server.pairingMessages(after: lastEventID) {
                    lastEventID = message.id ?? lastEventID
                    guard let kind = kind(of: message.text) else { continue }
                    if kind == "pair.offer", asked == nil {
                        asked = try await ask(message, code: code, willAsk: willAsk).map { ($0, message.computerID) }
                    } else if let (pairing, computerID) = asked, message.computerID == computerID {
                        if kind == "pair.reveal", !isCompared {
                            isCompared = true
                            let digits = try await pairing.digits(for: message.text)
                            let offer = Offer(
                                computerID: computerID, digits: digits, needsConfirmation: code.computerID == nil)
                            confirmed = try await compare(offer)
                        } else if kind == "pair.result" {
                            return try await pairing.finish(with: message.text, digitsConfirmed: confirmed)
                        }
                    }
                }
            } catch RelayFailure.unreachable {
                // The connection ended, for example while the app was in the background.
                // A new stream starts with the open offers.
                if asked == nil { lastEventID = nil }
            } catch RelayFailure.eventExpired {
                lastEventID = nil
            }
            try await sleep(.seconds(1))
        }
    }

    /// Answers one offer. Nil means that the offer belongs to another code.
    ///
    /// An offer with a good MAC gets one answer, and a failed answer ends the code. A new answer
    /// has a new nonce, so each one is one more chance to show the same digits.
    private func ask(
        _ message: RemoteControlServer.Message, code: PairingCode, willAsk: @Sendable (String) async -> Void
    ) async throws -> PhonePairing? {
        if let computerID = code.computerID, computerID != message.computerID { return nil }
        let pairing = try makePairing(code)
        let request: String
        do {
            request = try await pairing.request(for: message.text)
        } catch RemoteControlError.badMAC {
            return nil
        }
        // Before the post: the computer can have the request while the post still waits for its answer.
        await willAsk(message.computerID)
        do {
            try await server.post([request], to: message.computerID)
        } catch RelayFailure.refused(code: "remote.not_pairing", _), RelayFailure.unreachable,
            RelayFailure.eventExpired
        {
            // `pair` tries again after the last two, so they must not leave this function.
            throw RemoteControlError.expired
        }
        return pairing
    }

    private func kind(of text: String) -> String? {
        struct Kind: Decodable { let kind: String }
        return try? JSONDecoder().decode(Kind.self, from: Data(text.utf8)).kind
    }
}
