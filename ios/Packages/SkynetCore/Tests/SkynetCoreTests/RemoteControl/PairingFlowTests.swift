import Foundation
import Testing

@testable import SkynetCore

private let vectors = RemoteVectors.shared

@Suite(.timeLimit(.minutes(1))) struct PairingFlowTests {
    private let backend = PairingServer()
    private let clock = RelayManualClock()
    private let computer = TestComputer()
    private var computerID: String { vectors.pairing.computer_id }

    private func flow(account: String? = nil) async -> PairingFlow {
        await PairingFlow(server: backend.server, sleep: { [clock] in try await clock.sleep(for: $0) }) { code in
            try vectors.phonePairing(code: code, account: account)
        }
    }

    private func start(_ text: String, confirm: Bool? = nil) async -> (Task<PairedComputer, any Error>, Seen) {
        let flow = await flow()
        let seen = Seen()
        let task = Task {
            try await flow.run(code: text) { offer in
                await seen.add(offer)
                return confirm
            }
        }
        await eventually("The stream is open") { await backend.opened == 1 }
        return (task, seen)
    }

    private func request() async -> String {
        await eventually("The phone asks") { await !backend.posted.isEmpty }
        return await backend.posted[0]
    }

    actor Seen {
        private(set) var offers: [PairingFlow.Offer] = []
        func add(_ offer: PairingFlow.Offer) { offers.append(offer) }
    }

    @Test func aScannedCodePairsWithoutAQuestion() async throws {
        let (task, seen) = await start(vectors.pairing.qr_text)
        // An offer of another computer is not for this code.
        try await backend.emit(text: vectors.pairing.offer, from: String(computerID.reversed()))
        try await backend.emit(text: vectors.pairing.offer, from: computerID)
        let request = await request()
        #expect(await backend.routes.last == "POST /remote-control/computers/\(computerID)/commands")
        try await backend.emit(text: computer.reveal(for: request), from: computerID)
        try await backend.emit(text: computer.result(for: request), from: computerID)
        #expect(try await task.value == vectors.pairedComputer)
        #expect(
            await seen.offers == [.init(computerID: computerID, digits: vectors.pairing.digits, needsConfirmation: false)])
    }

    @Test(arguments: [true, false])
    func aTypedCodeNeedsTheAnswerOfThePerson(_ isSame: Bool) async throws {
        let (task, seen) = await start(vectors.pairing.typing_code, confirm: isSame)
        try await backend.emit(text: vectors.pairing.offer, from: computerID)
        let request = await request()
        try await backend.emit(text: computer.reveal(for: request), from: computerID)
        try await backend.emit(text: computer.result(for: request), from: computerID)
        if isSame {
            #expect(try await task.value == vectors.pairedComputer)
        } else {
            await #expect(throws: RemoteControlError.digitsNotConfirmed) { try await task.value }
        }
        #expect(await seen.offers.map(\.needsConfirmation) == [true])
    }

    @Test func theComputerCanRefuse() async throws {
        let (task, _) = await start(vectors.pairing.qr_text)
        try await backend.emit(text: vectors.pairing.offer, from: computerID)
        let request = await request()
        try await backend.emit(text: computer.reveal(for: request), from: computerID)
        try await backend.emit(text: computer.result(for: request, decision: "refused"), from: computerID)
        await #expect(throws: RemoteControlError.refused) { try await task.value }
    }

    @Test func aBrokenStreamContinuesAfterTheLastMessage() async throws {
        let (task, _) = await start(vectors.pairing.qr_text)
        try await backend.emit(text: vectors.pairing.offer, from: computerID, id: "7")
        let request = await request()
        await backend.breakStream()
        await eventually("The phone waits") { clock.delays.contains(.seconds(1)) }
        clock.advance(by: .seconds(1))
        await eventually("The phone opens a new stream") { await backend.opened == 2 }
        #expect(await backend.requests.last?.value(forHTTPHeaderField: "Last-Event-ID") == "7")
        try await backend.emit(text: computer.reveal(for: request), from: computerID)
        try await backend.emit(text: computer.result(for: request), from: computerID)
        #expect(try await task.value == vectors.pairedComputer)
    }

    @Test(arguments: [(true, RemoteControlError.badCode), (false, .expired)])
    func aCodeThatNoComputerShowsEnds(_ isTyped: Bool, _ error: RemoteControlError) async throws {
        let (task, seen) = await start(isTyped ? "0123-4567-89AB-CDEF-GHJK-MNPQ-R0" : vectors.pairing.qr_text)
        if isTyped { try await backend.emit(text: vectors.pairing.offer, from: computerID) }
        await eventually("The time limit runs") { clock.delays.contains(PairingFlow.offerTimeout) }
        clock.advance(by: PairingFlow.offerTimeout)
        await #expect(throws: error) { try await task.value }
        #expect(await backend.posted.isEmpty)
        #expect(await seen.offers.isEmpty)
    }

    /// A second answer to an offer would give the server one more try at the digits.
    @Test(arguments: [true, false])
    func aFailedRequestEndsTheCode(_ isRefused: Bool) async throws {
        if isRefused {
            await backend.answer(409, #"{"code":"remote.not_pairing"}"#)
        } else {
            await backend.fail(with: URLError(.networkConnectionLost))
        }
        let (task, seen) = await start(vectors.pairing.typing_code, confirm: true)
        try await backend.emit(text: vectors.pairing.offer, from: computerID)
        _ = await request()
        await backend.fail(with: nil)
        try await backend.emit(text: vectors.pairing.offer, from: computerID, id: "2")
        let limit = Task {
            try await Task.sleep(for: .seconds(3))
            task.cancel()
        }
        await #expect(throws: RemoteControlError.expired) { try await task.value }
        limit.cancel()
        #expect(await backend.routes.filter { $0.hasPrefix("POST") }.count == 1)
        #expect(await seen.offers.isEmpty)
    }

    @Test func theTimeLimitDoesNotEndAStartedPairing() async throws {
        let (task, _) = await start(vectors.pairing.qr_text)
        try await backend.emit(text: vectors.pairing.offer, from: computerID)
        let request = await request()
        await eventually("The time limit runs") { clock.delays.contains(PairingFlow.offerTimeout) }
        clock.advance(by: PairingFlow.offerTimeout)
        await eventually("The time limit ended") { clock.delays.isEmpty }
        try await backend.emit(text: computer.reveal(for: request), from: computerID)
        try await backend.emit(text: computer.result(for: request), from: computerID)
        #expect(try await task.value == vectors.pairedComputer)
    }
}
