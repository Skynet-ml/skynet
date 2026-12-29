import Foundation
import Testing

@testable import SkynetCore

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

private let vectors = RemoteVectors.shared

@Suite struct RemoteSessionTests {
    /// The fixed session as the phone has it.
    private func phoneSession(clock: RemoteClock = .system) async throws -> RemoteSession {
        let phone = try vectors.phoneHandshake(clock: clock)
        _ = try await phone.answer(to: vectors.session.hello)
        return try await phone.finish(with: vectors.session.finish)
    }

    @Test func opensAndMakesTheMessagesOfPython() async throws {
        let phone = try await phoneSession()
        let reply = vectors.session.to_phone
        let opened = try await phone.open(reply.wire)
        #expect(opened == RemoteMessage(type: reply.type, body: Data(hex: reply.body), counter: 1, missed: 0))
        let message = vectors.session.to_computer
        let sealed = try await phone.seal(type: message.type, body: Data(hex: message.body))
        #expect(try JSONValue(sealed) == JSONValue(message.wire))
        #expect(try await vectors.computerSession().open(sealed).body.hex == message.body)
    }

    @Test func byteFormsAreThoseOfPython() async throws {
        let session = vectors.session
        let values = vectors.sessionValues()
        #expect(values.transcript.hex == session.transcript)
        #expect(Data(SHA256.hash(data: values.transcript)).hex == session.transcript_hash)
        #expect(values.signatureBytes(role: .phone).hex == session.phone_signature_bytes)
        #expect(values.signatureBytes(role: .computer).hex == session.computer_signature_bytes)
        let computer = try vectors.computerSession()
        for (role, message) in [(RemoteRole.phone, session.to_computer), (.computer, session.to_phone)] {
            let header = await computer.headerBytes(
                sender: role, counter: 1, type: message.type, size: message.body.count / 2)
            #expect(header.hex == message.header_bytes)
        }
    }

    @Test func verifiesTheSignatureOfPython() throws {
        var answer = try WireFields(vectors.session.answer, kind: "session.answer")
        let signature = try answer.bytes("signature")
        let data = Data(hex: vectors.session.phone_signature_bytes)
        try verifyRemoteSignature(signature, of: data, publicKey: vectors.publicKey("device"))
        #expect(throws: RemoteControlError.badSignature) {
            try verifyRemoteSignature(signature, of: data, publicKey: vectors.publicKey("command"))
        }
        #expect(throws: RemoteControlError.badSignature) {
            try verifyRemoteSignature(signature, of: data + [0], publicKey: vectors.publicKey("device"))
        }
    }

    @Test(arguments: vectors.invalid.filter { ["hello", "finish"].contains($0.step) })
    func refusesABadHandshake(_ invalid: RemoteVectors.Invalid) async throws {
        let phone = try vectors.phoneHandshake()
        let expected = try #require(RemoteControlError(rawValue: invalid.error))
        if invalid.step == "hello" {
            await #expect(throws: expected) { try await phone.answer(to: invalid.wire) }
        } else {
            _ = try await phone.answer(to: vectors.session.hello)
            await #expect(throws: expected) { _ = try await phone.finish(with: invalid.wire) }
        }
        // The phone never gets a session, so it can send nothing.
        await #expect(throws: RemoteControlError.wrongState) { _ = try await phone.finish(with: vectors.session.finish) }
    }

    @Test(arguments: vectors.invalid.filter { $0.step.hasPrefix("to_") })
    func refusesAChangedMessage(_ invalid: RemoteVectors.Invalid) async throws {
        let session = invalid.side == "phone" ? try await phoneSession() : try vectors.computerSession()
        let expected = try #require(RemoteControlError(rawValue: invalid.error))
        await #expect(throws: expected) { try await session.open(invalid.wire) }
        // The refused message changed nothing.
        let valid = invalid.side == "phone" ? vectors.session.to_phone : vectors.session.to_computer
        #expect(try await session.open(valid.wire).missed == 0)
    }

    @Test func repeatedAndOldMessagesAreRefused() async throws {
        let phone = try await phoneSession()
        let computer = try vectors.computerSession()
        var texts: [String] = []
        for number in 0..<4 { texts.append(try await computer.seal(type: "chats.event", body: Data([UInt8(number)]))) }
        #expect(try await phone.open(texts[0]).missed == 0)
        #expect(try await phone.open(texts[2]).missed == 1)
        for old in [texts[0], texts[1], texts[2]] {
            await #expect(throws: RemoteControlError.replayed) { try await phone.open(old) }
        }
        #expect(try await phone.open(texts[3]).counter == 4)
    }

    @Test func stepsWorkOnceAndInOrder() async throws {
        let early = try vectors.phoneHandshake()
        await #expect(throws: RemoteControlError.wrongState) { _ = try await early.finish(with: vectors.session.finish) }
        await #expect(throws: RemoteControlError.wrongState) { try await early.answer(to: vectors.session.hello) }

        let twice = try vectors.phoneHandshake()
        _ = try await twice.answer(to: vectors.session.hello)
        await #expect(throws: RemoteControlError.wrongState) { try await twice.answer(to: vectors.session.hello) }
        await #expect(throws: RemoteControlError.wrongState) { _ = try await twice.finish(with: vectors.session.finish) }
    }

    @Test func aStoredComputerWithAnotherKeyIsRefused() throws {
        let changed = PairedComputer(
            computerID: vectors.pairing.computer_id, computerKey: vectors.publicKey("other"),
            account: vectors.pairing.account)
        #expect(throws: RemoteControlError.wrongComputer) {
            try PhoneHandshake(
                computer: changed, deviceKey: vectors.signer("device"), commandKey: vectors.publicKey("command"))
        }
    }

    @Test(arguments: [\TestClock.steady, \TestClock.wall] as [ReferenceWritableKeyPath<TestClock, TimeInterval> & Sendable])
    func sessionEndsAfter24Hours(_ moved: ReferenceWritableKeyPath<TestClock, TimeInterval> & Sendable) async throws {
        let time = TestClock()
        let phone = try await phoneSession(clock: time.clock)
        time[keyPath: moved] += 24 * 3600 - 1
        _ = try await phone.seal(type: "chats.send", body: Data())
        time[keyPath: moved] += 1
        await #expect(throws: RemoteControlError.expired) { try await phone.seal(type: "chats.send", body: Data()) }
        time[keyPath: moved] -= 3600
        await #expect(throws: RemoteControlError.expired) { try await phone.open(vectors.session.to_phone.wire) }
    }

    @Test func idleSessionDropsItsKeys() async throws {
        let time = TestClock()
        let phone = try await phoneSession(clock: time.clock)
        #expect(await !phone.isExpired())
        time.steady += 24 * 3600
        #expect(await phone.isExpired())
        // The clock goes back, but the keys are gone.
        time.steady -= 3600
        #expect(await phone.isExpired())
        await #expect(throws: RemoteControlError.expired) { try await phone.seal(type: "chats.send", body: Data()) }
    }

    @Test func lateFinishIsRefused() async throws {
        let time = TestClock()
        let phone = try vectors.phoneHandshake(clock: time.clock)
        _ = try await phone.answer(to: vectors.session.hello)
        time.steady += 60
        await #expect(throws: RemoteControlError.expired) { _ = try await phone.finish(with: vectors.session.finish) }
    }

    @Test func closeStopsBothDirections() async throws {
        let phone = try await phoneSession()
        await phone.close()
        await #expect(throws: RemoteControlError.closed) { try await phone.open(vectors.session.to_phone.wire) }
        await #expect(throws: RemoteControlError.closed) { try await phone.seal(type: "chats.send", body: Data()) }
    }

    @Test func limitsHold() async throws {
        let phone = try await phoneSession()
        for type in ["", "Chats", "chats.send\n", String(repeating: "a", count: 65), "é"] {
            await #expect(throws: RemoteControlError.malformed) { try await phone.seal(type: type, body: Data()) }
        }
        let largest = Data(repeating: 120, count: RemoteSession.maxBodyBytes)
        await #expect(throws: RemoteControlError.tooLarge) { try await phone.seal(type: "a", body: largest + [0]) }
        let text = try await phone.seal(type: "a", body: largest)
        #expect(try await vectors.computerSession().open(text).body == largest)
        let long = String(repeating: " ", count: RemoteSession.maxWireBytes + 1)
        await #expect(throws: RemoteControlError.tooLarge) { try await phone.open(long) }
    }

    @Test func newHandshakesHaveNewKeys() async throws {
        var keys: Set<String> = []
        for _ in 0..<3 {
            let phone = try PhoneHandshake(
                computer: vectors.pairedComputer, deviceKey: vectors.signer("device"),
                commandKey: vectors.publicKey("command"))
            var answer = try WireFields(await phone.answer(to: vectors.session.hello), kind: "session.answer")
            keys.insert(try answer.publicKey("one_time_key").hex)
        }
        #expect(keys.count == 3)
    }
}
