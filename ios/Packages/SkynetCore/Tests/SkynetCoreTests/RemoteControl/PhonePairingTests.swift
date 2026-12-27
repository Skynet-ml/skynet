import Foundation
import Testing

@testable import SkynetCore

private let vectors = RemoteVectors.shared

@Suite struct PhonePairingTests {
    @Test func fixedRunGivesTheFixedValues() async throws {
        let pairing = vectors.pairing
        let phone = try vectors.phonePairing()
        let request = try await phone.request(for: pairing.offer)
        #expect(try TestComputer().transcript(for: request).hex == pairing.transcript)
        #expect(try JSONValue(request) == JSONValue(pairing.request))
        #expect(try await phone.digits(for: pairing.reveal) == pairing.digits)
        #expect(try await phone.finish(with: pairing.result, digitsConfirmed: nil) == vectors.pairedComputer)
    }

    @Test func byteFormsAndKeysAreThoseOfPython() throws {
        let pairing = vectors.pairing
        let secret = try vectors.pairingSecret
        let transcript = Data(hex: pairing.transcript)
        #expect(remoteComputerID(for: vectors.publicKey("computer")) == pairing.computer_id)
        #expect(
            remotePhoneID(deviceKey: vectors.publicKey("device"), commandKey: vectors.publicKey("command"))
                == pairing.phone_id)
        let commitment = PairingCrypto.commitment(
            nonce: Data(hex: pairing.computer_nonce), computerKey: vectors.publicKey("computer"))
        #expect(commitment.hex == pairing.commitment)
        #expect(
            PairingCrypto.offerBytes(
                versions: [1], account: pairing.account, computerID: pairing.computer_id,
                computerKey: vectors.publicKey("computer"), commitment: commitment
            ).hex == pairing.offer_bytes)
        #expect(PairingCrypto.revealBytes(transcript: transcript).hex == pairing.reveal_bytes)
        #expect(PairingCrypto.resultBytes(transcript: transcript, decision: "allowed").hex == pairing.result_bytes)
        #expect(PairingCrypto.digits(secret: secret, transcript: transcript) == pairing.digits)
    }

    @Test(arguments: vectors.invalid.filter { ["offer", "reveal", "result"].contains($0.step) })
    func refusesABadMessage(_ invalid: RemoteVectors.Invalid) async throws {
        let phone = try vectors.phonePairing()
        let expected = try #require(RemoteControlError(rawValue: invalid.error))
        if invalid.step == "offer" {
            await #expect(throws: expected) { try await phone.request(for: invalid.wire) }
        } else {
            _ = try await phone.request(for: vectors.pairing.offer)
            if invalid.step == "reveal" {
                await #expect(throws: expected) { try await phone.digits(for: invalid.wire) }
            } else {
                _ = try await phone.digits(for: vectors.pairing.reveal)
                await #expect(throws: expected) { try await phone.finish(with: invalid.wire, digitsConfirmed: nil) }
            }
        }
        // The error ended the pairing, so no later message can give a computer.
        await #expect(throws: RemoteControlError.wrongState) { try await phone.finish(with: vectors.pairing.result, digitsConfirmed: nil) }
    }

    @Test func stepsWorkOnceAndInOrder() async throws {
        let early = try vectors.phonePairing()
        await #expect(throws: RemoteControlError.wrongState) { try await early.digits(for: vectors.pairing.reveal) }
        await #expect(throws: RemoteControlError.wrongState) { try await early.request(for: vectors.pairing.offer) }

        // No computer before the person can compare the digits.
        let noDigits = try vectors.phonePairing()
        _ = try await noDigits.request(for: vectors.pairing.offer)
        await #expect(throws: RemoteControlError.wrongState) {
            try await noDigits.finish(with: vectors.pairing.result, digitsConfirmed: nil)
        }

        let twice = try vectors.phonePairing()
        _ = try await twice.request(for: vectors.pairing.offer)
        await #expect(throws: RemoteControlError.wrongState) { try await twice.request(for: vectors.pairing.offer) }
    }

    @Test(arguments: [\TestClock.steady, \TestClock.wall] as [ReferenceWritableKeyPath<TestClock, TimeInterval> & Sendable])
    func eachStepEndsAfterFiveMinutes(_ moved: ReferenceWritableKeyPath<TestClock, TimeInterval> & Sendable) async throws {
        let time = TestClock()
        let phone = try vectors.phonePairing(clock: time.clock)
        time[keyPath: moved] += 299
        _ = try await phone.request(for: vectors.pairing.offer)
        time[keyPath: moved] += 299
        _ = try await phone.digits(for: vectors.pairing.reveal)
        time[keyPath: moved] += 300
        await #expect(throws: RemoteControlError.expired) { try await phone.finish(with: vectors.pairing.result, digitsConfirmed: nil) }
    }

    @Test(arguments: vectors.confirmations)
    func aTypedCodeNeedsThePersonOnThePhone(_ confirmation: RemoteVectors.Confirmation) async throws {
        let code =
            confirmation.code == "typed"
            ? try PairingCode(typed: vectors.pairing.typing_code) : try PairingCode(scanned: vectors.pairing.qr_text)
        let phone = try vectors.phonePairing(code: code)
        _ = try await phone.request(for: vectors.pairing.offer)
        _ = try await phone.digits(for: vectors.pairing.reveal)
        guard let error = confirmation.error else {
            let computer = try await phone.finish(
                with: vectors.pairing.result, digitsConfirmed: confirmation.confirmed)
            #expect(computer == vectors.pairedComputer)
            return
        }
        let expected = try #require(RemoteControlError(rawValue: error))
        await #expect(throws: expected) {
            try await phone.finish(with: vectors.pairing.result, digitsConfirmed: confirmation.confirmed)
        }
        // The pairing is over: a later "yes" gives nothing.
        await #expect(throws: RemoteControlError.wrongState) {
            try await phone.finish(with: vectors.pairing.result, digitsConfirmed: true)
        }
    }

    @Test func changedNameOrKeysChangeTheDigits() async throws {
        var digits: Set<String> = [vectors.pairing.digits]
        let other = vectors.publicKey("other")
        for phone in [
            try vectors.phonePairing(name: "Other phone"), try vectors.phonePairing(deviceKey: other),
            try vectors.phonePairing(commandKey: other), try vectors.phonePairing(nonce: Data(count: 32)),
        ] {
            let request = try await phone.request(for: vectors.pairing.offer)
            digits.insert(try await phone.digits(for: TestComputer().reveal(for: request)))
        }
        #expect(digits.count == 5)
    }

    @Test func accountsAreComparedAsBytes() async throws {
        // Swift says that these two texts are equal. Python does not.
        #expect("\u{e9}" == "e\u{301}")
        let phone = try vectors.phonePairing(account: "e\u{301}")
        var fields = try WireFields(vectors.pairing.offer, kind: "pair.offer")
        let key = try fields.publicKey("computer_key")
        let commitment = try fields.bytes("commitment")
        let data = PairingCrypto.offerBytes(
            versions: [1], account: "\u{e9}", computerID: vectors.pairing.computer_id, computerKey: key,
            commitment: commitment)
        let offer = encodeWire(
            "pair.offer",
            [
                ("versions", .array([.integer(1)])), ("account", .string("\u{e9}")),
                ("computer_id", .string(vectors.pairing.computer_id)), ("computer_key", .string(key.base64URL)),
                ("commitment", .string(commitment.base64URL)),
                (
                    "mac",
                    .string(
                        try PairingCrypto.mac(secret: vectors.pairingSecret, role: .computer, data: data)
                            .base64URL)
                ),
            ])
        await #expect(throws: RemoteControlError.wrongAccount) { try await phone.request(for: offer) }
    }

    @Test(arguments: vectors.typed_codes)
    func readsATypedCode(_ code: RemoteVectors.TypedCode) throws {
        guard let same = code.same_as else {
            #expect(throws: RemoteControlError.badCode) { try PairingCode(typed: code.text) }
            return
        }
        #expect(try PairingCode(typed: code.text).secret == PairingCode(typed: same).secret)
        #expect(try PairingCode(typed: code.text).computerID == nil)
    }

    @Test func typedCodeHoldsTheSecret() throws {
        #expect(try PairingCode(typed: vectors.pairing.typing_code).secret == PairingCode(scanned: vectors.pairing.qr_text).secret)
    }

    @Test(arguments: vectors.qr_texts)
    func readsAQRText(_ code: RemoteVectors.QRText) throws {
        guard let error = code.error else {
            let read = try PairingCode(scanned: code.text)
            #expect(read.secret == RemoteVectors.testBytes("pairing secret", count: 16))
            #expect(read.computerID == vectors.pairing.computer_id)
            return
        }
        let expected = try #require(RemoteControlError(rawValue: error))
        #expect(throws: expected) { try PairingCode(scanned: code.text) }
    }

    @Test(arguments: vectors.phone_names)
    func cleansAPhoneName(_ name: RemoteVectors.PhoneName) {
        #expect(sameBytes(cleanPhoneName(name.typed), name.clean))
    }

    @Test func nameWithNothingToShowIsRefused() {
        #expect(throws: RemoteControlError.malformed) { try vectors.phonePairing(name: " \u{200b}\n") }
    }

    @Test func newPairingsHaveNewNonces() async throws {
        var nonces: Set<String> = []
        for _ in 0..<3 {
            let phone = try PhonePairing(
                code: PairingCode(scanned: vectors.pairing.qr_text), account: vectors.pairing.account, phoneName: "a",
                deviceKey: vectors.publicKey("device"), commandKey: vectors.publicKey("command"))
            var fields = try WireFields(await phone.request(for: vectors.pairing.offer), kind: "pair.request")
            nonces.insert(try fields.bytes("phone_nonce", count: 32).hex)
        }
        #expect(nonces.count == 3)
    }

    @Test func everyVectorCodeExistsInSwift() {
        for invalid in vectors.invalid {
            #expect(RemoteControlError(rawValue: invalid.error) != nil, "\(invalid.error)")
        }
    }

    @Test(arguments: vectors.strict_json)
    func readsTheSameJSONAsPython(_ text: RemoteVectors.StrictJSON) throws {
        func read() throws -> Data {
            var fields = try WireFields(text.wire, kind: "session.finish")
            let id = try fields.bytes("session_id", count: 32)
            _ = try fields.bytes("signature", count: 64)
            try fields.end()
            return id
        }
        if text.accepted {
            #expect(try read().hex == vectors.session.session_id)
        } else {
            #expect(throws: RemoteControlError.malformed) { try read() }
        }
    }
}

/// JSON text compared by value.
struct JSONValue: Equatable {
    let value: NSDictionary

    init(_ text: String) throws {
        let object = try JSONSerialization.jsonObject(with: Data(text.utf8))
        value = object as? NSDictionary ?? [:]
    }
}
