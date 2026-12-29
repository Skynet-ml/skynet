import Foundation
import Testing

@testable import SkynetCore

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

/// The first two messages of a direct connection, made by Python.
private struct DirectVectors: Decodable {
    let computer_id, phone_id, tls_hash, challenge, challenge_message, answer_bytes, answer: String
    let public_keys: [String: String]

    static func read() throws -> DirectVectors {
        try JSONDecoder().decode(
            DirectVectors.self, from: Data(contentsOf: RemoteVectors.folder.appendingPathComponent("direct.json")))
    }

    func isSigned(_ signature: Data, _ bytes: Data) throws -> Bool {
        let key = try P256.Signing.PublicKey(x963Representation: Data(hex: public_keys["device"]!))
        return try key.isValidSignature(P256.Signing.ECDSASignature(rawRepresentation: signature), for: bytes)
    }
}

struct DirectRouteTests {
    let home = FakeHome()
    let clock = RelayManualClock()
    let address = RouteChooserTests.home
    let socket: FakeSocket

    init() { socket = FakeSocket(home: home, address: address) }

    private func makeRoute(keyHash: Data = FakeHome.keyHash) throws -> DirectRoute {
        try DirectRoute(
            socket: socket, keyHash: keyHash,
            identity: DirectIdentity(
                computerID: "c1", phoneID: "p1", deviceKey: RemoteVectors.shared.signer("device")),
            clock: clock)
    }

    private func fails(_ route: DirectRoute) async {
        await #expect(throws: RelayFailure.unreachable) { _ = try await route.events(after: nil) }
    }

    @Test func thePhoneProvesItselfBeforeAnyMessage() async throws {
        let route = try makeRoute()
        await #expect(throws: RelayFailure.unreachable) { try await route.post([Data()]) }
        let stream = try await route.events(after: nil)
        try await route.post([Data("a".utf8), Data("b".utf8)])
        #expect(socket.sent.dropFirst() == [Data("a".utf8), Data("b".utf8)])

        var answer = try WireFields(String(decoding: socket.sent[0], as: UTF8.self), kind: "direct.answer")
        #expect(try answer.string("phone_id") == "p1")
        let signature = try answer.bytes("signature", count: 64)
        try answer.end()
        let signed = DirectChallenge.signedBytes(
            challenge: FakeSocket.challenge, computerID: "c1", phoneID: "p1", keyHash: FakeHome.keyHash)
        #expect(try DirectVectors.read().isSigned(signature, signed))
        withExtendedLifetime(stream) {}
    }

    @Test func thePhoneAndPythonMakeTheSameBytes() throws {
        let vectors = try DirectVectors.read()
        let challenge = try DirectChallenge.read(Data(vectors.challenge_message.utf8))
        #expect(challenge == Data(hex: vectors.challenge))
        let bytes = DirectChallenge.signedBytes(
            challenge: challenge, computerID: vectors.computer_id, phoneID: vectors.phone_id,
            keyHash: Data(hex: vectors.tls_hash))
        #expect(bytes == Data(hex: vectors.answer_bytes))
        let keyInfo = Data(hex: vectors.public_keys["tls"]!)
        #expect(Data(SHA256.hash(data: keyInfo)) == Data(hex: vectors.tls_hash))

        var answer = try WireFields(vectors.answer, kind: "direct.answer")
        #expect(try answer.string("phone_id") == vectors.phone_id)
        let signature = try answer.bytes("signature", count: 64)
        #expect(try vectors.isSigned(signature, bytes))
        #expect(DirectChallenge.answer(phoneID: vectors.phone_id, signature: signature) == Data(vectors.answer.utf8))
    }

    @Test func aDifferentKeyGetsNoData() async throws {
        home.set(address.host, .wrongKey)
        let route = try makeRoute()
        await fails(route)
        #expect(socket.sent.isEmpty)
        #expect(socket.isClosed)
        #expect(await route.problem == .wrongKey)
    }

    @Test func aSocketThatDoesNotCheckTheKeyGetsNoData() async throws {
        home.set(address.host, .noKeyCheck)
        let route = try makeRoute()
        await fails(route)
        #expect(socket.sent.isEmpty)
        #expect(await route.problem == .wrongKey)
    }

    @Test func aMissingKeyHashAcceptsNoKey() async throws {
        await fails(try makeRoute(keyHash: Data()))
        #expect(socket.sent.isEmpty)
    }

    @Test func refusedLocalAccessHasItsOwnProblem() async throws {
        home.set(address.host, .accessRefused)
        let route = try makeRoute()
        await fails(route)
        #expect(await route.problem == .localAccessRefused)
    }

    @Test func aBadChallengeIsNotSigned() {
        let good = Data(count: 32).base64URL
        #expect(throws: Never.self) {
            try DirectChallenge.read(Data(#"{"kind":"direct.challenge","challenge":"\#(good)"}"#.utf8))
        }
        for text in [
            "", "{}", #"{"challenge":"\#(good)"}"#, #"{"kind":"direct.answer","challenge":"\#(good)"}"#,
            #"{"kind":"direct.challenge","challenge":"AAAA"}"#,
            #"{"kind":"direct.challenge","challenge":"\#(good)","more":"1"}"#,
            #"{"kind":"direct.challenge","challenge":"\#(Data(count: 33).base64URL)"}"#,
        ] {
            #expect(throws: RelayFailure.badEvent, "\(text)") { try DirectChallenge.read(Data(text.utf8)) }
        }
    }

    @Test func aCancelledTryClosesTheSocket() async throws {
        home.set(address.host, .silent)
        let route = try makeRoute()
        let attempt = Task { try await route.events(after: nil) }
        await eventually("open") { home.notes == ["try \(address.host)"] }
        attempt.cancel()
        _ = await attempt.result
        #expect(socket.isClosed)
    }

    @Test func aRouteOpensOneTime() async throws {
        let route = try makeRoute()
        let stream = try await route.events(after: nil)
        await fails(route)
        #expect(!socket.isClosed)
        withExtendedLifetime(stream) {}
    }

    @Test func aTooLargeMessageIsNotSent() async throws {
        let route = try makeRoute()
        let stream = try await route.events(after: nil)
        await #expect(throws: RelayFailure.limit) {
            try await route.post([Data([1]), Data(count: DirectRoute.maxMessageBytes + 1)])
        }
        #expect(socket.sent.count == 1)
        withExtendedLifetime(stream) {}
    }

    /// Lets one tick of the life check pass.
    private func tick(_ pings: Int) async {
        await eventually("tick \(pings)") { clock.delays == [DirectRoute.pingTime] }
        clock.advance(by: DirectRoute.pingTime)
        await eventually("ping \(pings)") { socket.pings == pings }
    }

    @Test func aSilentComputerEndsTheStream() async throws {
        let stream = try await makeRoute().events(after: nil)
        for number in 1...5 { await tick(number) }
        #expect(!socket.isClosed)
        socket.answersPing = false
        // The last answer came at 50 seconds.
        await tick(6)
        await tick(7)
        #expect(!socket.isClosed)
        await eventually("last tick") { clock.delays == [DirectRoute.pingTime] }
        clock.advance(by: DirectRoute.pingTime)
        await #expect(throws: (any Error).self) { for try await _ in stream {} }
        #expect(socket.isClosed)
    }

    @Test func aProbeClosesOnlyADeadConnection() async throws {
        let route = try makeRoute()
        let stream = try await route.events(after: nil)
        await route.probe()
        #expect(!socket.isClosed)
        socket.answersPing = false
        let probe = Task { await route.probe() }
        await eventually("wait") { clock.delays.contains(DirectRoute.probeTime) }
        clock.advance(by: DirectRoute.probeTime)
        await probe.value
        #expect(socket.isClosed)
        withExtendedLifetime(stream) {}
    }

    @Test func theEndOfTheReaderClosesTheSocket() async throws {
        let stream = try await makeRoute().events(after: nil)
        let reader = Task { for try await _ in stream {} }
        reader.cancel()
        _ = await reader.result
        await eventually("closed") { socket.isClosed }
    }

    @Test func theKeyInfoOfAP256KeyHasTheStandardHeader() throws {
        let key = Data([4]) + Data(repeating: 1, count: 64)
        let info = try #require(DirectKey.publicKeyInfo(p256: key))
        #expect(info.count == 91)
        #expect(info.prefix(4) == Data([0x30, 0x59, 0x30, 0x13]))
        #expect(info.suffix(65) == key)
        #expect(DirectKey.publicKeyInfo(p256: Data(count: 65)) == nil)
        #expect(DirectKey.publicKeyInfo(p256: Data([4])) == nil)
    }
}
