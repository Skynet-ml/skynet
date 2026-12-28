import Foundation
import Observation
import SkynetCore

/// The steps from "Add a computer" to a paired computer.
@MainActor
@Observable
final class AddComputerModel {
    enum Step: Equatable {
        case explain
        case scan
        case typeCode(cameraRefused: Bool)
        case connecting
        case compare(PairingOffer)
        case paired(SavedComputer)
        case failed(PairingFailure)
    }

    private(set) var step = Step.explain

    @ObservationIgnored private let services: ComputerServices
    @ObservationIgnored private let replacedID: String?
    @ObservationIgnored private let sleep: @Sendable (Duration) async throws -> Void
    @ObservationIgnored private var pairing: (any ComputerPairing)?
    /// Changes with each new try and each cancel.
    @ObservationIgnored private var attempt = 0
    /// Runs before a pairing is saved or replaced, with the id of the computer.
    @ObservationIgnored var willSave: (String) -> Void = { _ in }

    /// - Parameter replacedID: The old pairing, when the key of the computer changed.
    init(
        services: ComputerServices, replacing replacedID: String? = nil,
        sleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) }
    ) {
        self.services = services
        self.replacedID = replacedID
        self.sleep = sleep
    }

    /// Opens the scanner. This is the only place that asks for the camera.
    func scan() async {
        cancel()
        let before = attempt
        let isAllowed = await services.camera.request()
        guard before == attempt else { return }
        step = isAllowed ? .scan : .typeCode(cameraRefused: true)
    }

    func typeCode() {
        cancel()
        step = .typeCode(cameraRefused: false)
    }

    /// Pairs with a scanned or typed code. The scanner can report the same code again.
    func submit(_ code: String) async {
        let code = code.trimmingCharacters(in: .whitespacesAndNewlines)
        switch step {
        case .scan, .typeCode: break
        default: return
        }
        guard !code.isEmpty else { return }

        let pairing = services.makePairing()
        self.pairing = pairing
        step = .connecting
        do {
            let offer = try await pairing.start(code: code)
            guard isCurrent(pairing) else { return }
            step = .compare(offer)
            let computer = try await allow(pairing)
            guard isCurrent(pairing) else { return }
            try save(computer)
            self.pairing = nil
            step = .paired(computer)
        } catch {
            guard isCurrent(pairing) else { return }
            cancel()
            step = .failed(PairingFailure(error))
        }
    }

    /// The answer to "Do both screens show the same digits?".
    func confirm(_ isSame: Bool) {
        guard case .compare(var offer) = step, offer.needsConfirmation else { return }
        offer.needsConfirmation = false
        step = .compare(offer)
        pairing?.confirm(isSame)
    }

    /// Ends the present try on this phone. The computer does not hear of it, so a person can still choose
    /// "Allow" there until the code ends. The pairing then removes what that made.
    func cancel() {
        pairing?.cancel()
        pairing = nil
        attempt += 1
        step = .explain
    }

    private func isCurrent(_ pairing: any ComputerPairing) -> Bool {
        self.pairing.map { $0 === pairing } ?? false
    }

    /// The code is valid for 5 minutes, so a longer wait has no use.
    private func allow(_ pairing: any ComputerPairing) async throws -> SavedComputer {
        try await withThrowingTaskGroup(of: SavedComputer.self) { group in
            group.addTask { try await pairing.waitForAllow() }
            group.addTask { [sleep] in
                try await sleep(.seconds(5 * 60))
                throw PairingFailure.expired
            }
            defer { group.cancelAll() }
            return try await group.next()!
        }
    }

    private func save(_ computer: SavedComputer) throws {
        willSave(computer.id)
        do {
            try services.store.save(computer)
        } catch {
            throw PairingFailure.notSaved
        }
        if let replacedID, replacedID != computer.id {
            willSave(replacedID)
            try? services.store.delete(replacedID)
        }
    }
}
