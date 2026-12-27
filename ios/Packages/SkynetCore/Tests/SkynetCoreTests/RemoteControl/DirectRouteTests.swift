import Foundation
import Testing

@testable import SkynetCore

struct DirectRouteTests {
    let home = FakeHome()
    let clock = RelayManualClock()
    let address = RouteChooserTests.home
    let socket: FakeSocket

    init() { socket = FakeSocket(home: home, address: address) }

    private func makeRoute(keyHash: Data = FakeHome.keyHash) -> DirectRoute {
        DirectRoute(
            socket: socket, keyHash: keyHash,
            identity: DirectIdentity(computerID: "c1", phoneID: "p1") { Data("signed ".utf8) + $0 }, clock: clock)
    }

    private func fails(_ route: DirectRoute) async {
        await #expect(throws: RelayFailure.unreachable) { _ = try await route.events(after: nil) }
    }

    @Test func thePhoneProvesItselfBeforeAnyMessage() async throws {
        let route = makeRoute()
        await #expect(throws: RelayFailure.unreachable) { try await route.post([Data()]) }
        let stream = try await route.events(after: nil)
        try await route.post([Data("a".utf8), Data("b".utf8)])
        #expect(socket.sent.dropFirst() == [Data("a".utf8), Data("b".utf8)])

        let answer = try #require(JSONSerialization.jsonObject(with: socket.sent[0]) as? [String: String])
        #expect(answer["phone"] == "p1")
        let signature = try #require(answer["signature"].flatMap { Data(base64Encoded: $0) })
        var signed = Data("signed ".utf8)
        signed.append(DirectChallenge.signedBytes(
            challenge: FakeSocket.challenge, computerID: "c1", keyHash: FakeHome.keyHash))
        #expect(signature == signed)
        withExtendedLifetime(stream) {}
    }

    @Test func theSignedBytesHaveOneFixedForm() {
        let bytes = DirectChallenge.signedBytes(
            challenge: Data([1, 2]), computerID: "c1", keyHash: Data([3]))
        // One long sum takes the compiler on a Mac too long.
        var expected = Data([0, 0, 0, 23])
        expected.append(Data("skynet-remote-direct-v1".utf8))
        expected.append(Data([0, 0, 0, 2, 1, 2, 0, 0, 0, 2]))
        expected.append(Data("c1".utf8))
        expected.append(Data([0, 0, 0, 1, 3]))
        #expect(bytes == expected)
    }

    @Test func aDifferentKeyGetsNoData() async {
        home.set(address.host, .wrongKey)
        let route = makeRoute()
        await fails(route)
        #expect(socket.sent.isEmpty)
        #expect(socket.isClosed)
        #expect(await route.problem == .wrongKey)
    }

    @Test func aSocketThatDoesNotCheckTheKeyGetsNoData() async {
        home.set(address.host, .noKeyCheck)
        let route = makeRoute()
        await fails(route)
        #expect(socket.sent.isEmpty)
        #expect(await route.problem == .wrongKey)
    }

    @Test func aMissingKeyHashAcceptsNoKey() async {
        await fails(makeRoute(keyHash: Data()))
        #expect(socket.sent.isEmpty)
    }

    @Test func refusedLocalAccessHasItsOwnProblem() async {
        home.set(address.host, .accessRefused)
        let route = makeRoute()
        await fails(route)
        #expect(await route.problem == .localAccessRefused)
    }

    @Test func aBadChallengeIsNotSigned() async throws {
        for text in ["", "{}", #"{"challenge":"AAAA"}"#] {
            #expect(throws: (any Error).self) { try DirectChallenge.read(Data(text.utf8)) }
        }
        let long = Data(repeating: 1, count: 65).base64EncodedString()
        #expect(throws: (any Error).self) { try DirectChallenge.read(Data(#"{"challenge":"\#(long)"}"#.utf8)) }
    }

    @Test func aCancelledTryClosesTheSocket() async {
        home.set(address.host, .silent)
        let route = makeRoute()
        let attempt = Task { try await route.events(after: nil) }
        await eventually("open") { home.notes == ["try \(address.host)"] }
        attempt.cancel()
        _ = await attempt.result
        #expect(socket.isClosed)
    }

    @Test func aRouteOpensOneTime() async throws {
        let route = makeRoute()
        let stream = try await route.events(after: nil)
        await fails(route)
        #expect(!socket.isClosed)
        withExtendedLifetime(stream) {}
    }

    @Test func aTooLargeMessageIsNotSent() async throws {
        let route = makeRoute()
        let stream = try await route.events(after: nil)
        await #expect(throws: RelayFailure.limit) {
            try await route.post([Data([1]), Data(count: DirectRoute.maxMessageBytes + 1)])
        }
        #expect(socket.sent.count == 1)
        withExtendedLifetime(stream) {}
    }

    @Test func aSilentComputerEndsTheStream() async throws {
        let stream = try await makeRoute().events(after: nil)
        await eventually("first wait") { clock.delays == [.seconds(15)] }
        clock.advance(by: .seconds(15))
        await eventually("answered") { socket.pings == 1 && clock.delays == [.seconds(15)] }
        socket.answersPing = false
        clock.advance(by: .seconds(15))
        await eventually("no answer") { socket.pings == 2 && clock.delays == [.seconds(10)] }
        clock.advance(by: .seconds(10))
        await #expect(throws: (any Error).self) { for try await _ in stream {} }
        #expect(socket.isClosed)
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
