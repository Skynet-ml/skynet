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

    enum PostFailure: CaseIterable {
        case notPairing, connectionLost, cursorExpired, consent, cancelled

        /// A failure that the flow does not try again keeps its own text for the person.
        var expected: any Error {
            switch self {
            case .notPairing, .connectionLost, .cursorExpired: RemoteControlError.expired
            case .consent: RelayFailure.noConsent
            case .cancelled: CancellationError()
            }
        }
    }

    /// The server picks the error, so no failed answer can lead to a second answer.
    @Test(arguments: PostFailure.allCases)
    func aFailedRequestEndsTheCode(_ failure: PostFailure) async throws {
        switch failure {
        case .notPairing: await backend.answer(409, #"{"code":"remote.not_pairing"}"#)
        case .connectionLost: await backend.fail(with: URLError(.networkConnectionLost))
        case .cursorExpired: await backend.answer(409, #"{"code":"remote.cursor_expired"}"#)
        case .consent: await backend.answer(403, #"{"code":"ai_consent.required"}"#)
        case .cancelled: await backend.fail(with: CancellationError())
        }
        let (task, seen) = await start(vectors.pairing.typing_code, confirm: true)
        try await backend.emit(text: vectors.pairing.offer, from: computerID)
        _ = await request()
        await backend.fail(with: nil)
        await eventually("The flow ended, or it waits to try again") {
            clock.delays.isEmpty || clock.delays.contains(.seconds(1))
        }
        if !clock.delays.isEmpty {
            clock.advance(by: .seconds(1))
            await eventually("The phone opens a new stream") { await backend.opened == 2 }
        }
        try await backend.emit(text: vectors.pairing.offer, from: computerID, id: "2")
        let limit = Task {
            try await Task.sleep(for: .seconds(3))
            task.cancel()
        }
        let error = await #expect(throws: (any Error).self) { try await task.value }
        limit.cancel()
        #expect(error.map { String(describing: $0) } == String(describing: failure.expected))
        #expect(await postCount() == 1)
        #expect(await seen.offers.isEmpty)
    }

    private func postCount() async -> Int { await backend.routes.filter { $0.hasPrefix("POST") }.count }

    /// After the one answer, a broken stream or an expired event id opens a stream with all open offers again.
    @Test(arguments: [EventStreamError.status(409, code: "remote.cursor_expired") as any Error, URLError(.timedOut)])
    func aNewStreamDoesNotAnswerAgain(_ error: any Error) async throws {
        let (task, seen) = await start(vectors.pairing.qr_text)
        try await backend.emit(text: vectors.pairing.offer, from: computerID)
        let request = await request()
        await backend.breakStream(error)
        await eventually("The phone waits") { clock.delays.contains(.seconds(1)) }
        clock.advance(by: .seconds(1))
        await eventually("The phone opens a new stream") { await backend.opened == 2 }
        try await backend.emit(text: vectors.pairing.offer, from: computerID, id: "2")
        try await backend.emit(text: computer.reveal(for: request), from: computerID)
        try await backend.emit(text: computer.result(for: request), from: computerID)
        #expect(try await task.value == vectors.pairedComputer)
        #expect(await postCount() == 1)
        #expect(await seen.offers.count == 1)
    }

    @Test func theTimeLimitDoesNotEndAStartedPairing() async throws {
        let (task, seen) = await start(vectors.pairing.qr_text)
        try await backend.emit(text: vectors.pairing.offer, from: computerID)
        let request = await request()
        await eventually("The time limit runs") { clock.delays.contains(PairingFlow.offerTimeout) }
        clock.advance(by: PairingFlow.offerTimeout)
        await eventually("The limit for the digits runs") { clock.delays == [PairingFlow.offerTimeout] }
        try await backend.emit(text: computer.reveal(for: request), from: computerID)
        await eventually("The person sees the digits") { await seen.offers.count == 1 }
        clock.advance(by: PairingFlow.offerTimeout)
        await eventually("The time limit ended") { clock.delays.isEmpty }
        try await backend.emit(text: computer.result(for: request), from: computerID)
        #expect(try await task.value == vectors.pairedComputer)
    }

    /// The request can be at the computer, so the limit for the offer must not end the pairing.
    @Test(arguments: [true, false], [true, false])
    func anOfferJustBeforeTheLimitCountsWhileThePostRuns(_ isTyped: Bool, _ isRefused: Bool) async throws {
        await backend.startSlowPost()
        if isRefused { await backend.answer(403, #"{"code":"ai_consent.required"}"#) }
        let (task, seen) = await start(
            isTyped ? vectors.pairing.typing_code : vectors.pairing.qr_text, confirm: isTyped ? true : nil)
        await eventually("The time limit runs") { clock.delays == [PairingFlow.offerTimeout] }
        clock.advance(by: PairingFlow.offerTimeout - .milliseconds(1))
        try await backend.emit(text: vectors.pairing.offer, from: computerID)
        let request = await request()
        clock.advance(by: .milliseconds(1))
        await eventually("The limit for the digits runs") { clock.delays == [PairingFlow.offerTimeout] }
        await backend.endSlowPost()
        if isRefused {
            await #expect(throws: RelayFailure.noConsent) { try await task.value }
            return
        }
        try await backend.emit(text: computer.reveal(for: request), from: computerID)
        try await backend.emit(text: computer.result(for: request), from: computerID)
        #expect(try await task.value == vectors.pairedComputer)
        #expect(await postCount() == 1)
        #expect(await seen.offers.count == 1)
    }

    /// A post with no end must not keep the person waiting.
    @Test func aPostWithNoAnswerEndsTheCode() async throws {
        await backend.startSlowPost()
        let (task, seen) = await start(vectors.pairing.typing_code)
        try await backend.emit(text: vectors.pairing.offer, from: computerID)
        _ = await request()
        for _ in 1...2 {
            await eventually("A time limit runs") { clock.delays == [PairingFlow.offerTimeout] }
            clock.advance(by: PairingFlow.offerTimeout)
        }
        await #expect(throws: RemoteControlError.expired) { try await task.value }
        #expect(await seen.offers.isEmpty)
    }

    /// The computer can stop, or refuse the request and send nothing.
    @Test(arguments: [true, false])
    func aComputerThatShowsNoDigitsEndsTheCode(_ isTyped: Bool) async throws {
        let (task, seen) = await start(isTyped ? vectors.pairing.typing_code : vectors.pairing.qr_text)
        try await backend.emit(text: vectors.pairing.offer, from: computerID)
        _ = await request()
        for _ in 1...2 {
            await eventually("A time limit runs") { clock.delays == [PairingFlow.offerTimeout] }
            clock.advance(by: PairingFlow.offerTimeout)
        }
        let limit = Task {
            try await Task.sleep(for: .seconds(3))
            task.cancel()
        }
        await #expect(throws: RemoteControlError.expired) { try await task.value }
        limit.cancel()
        #expect(await seen.offers.isEmpty)
    }
}
