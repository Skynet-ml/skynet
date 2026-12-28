import Foundation
import Testing

@testable import SkynetCore

@Suite(.timeLimit(.minutes(1))) struct RemoteControlServerTests {
    private let backend = PairingServer()

    @Test func readsPairedAndOtherComputers() async throws {
        await backend.answer(
            200,
            """
            [{"name":"Studio","removal_id":"r1","paired":true,"id":"c1","pairing_id":"rp_1","platform":"mac",
              "enabled":true,"last_seen_at":"2026-12-28T10:00:00.123456Z"},
             {"name":"Office","removal_id":"r2","paired":false}]
            """)
        let computers = try await backend.server.computers()
        #expect(computers.map(\.name) == ["Studio", "Office"])
        #expect(computers[0].pairingID == "rp_1")
        #expect(abs((computers[0].lastSeen?.timeIntervalSince1970 ?? 0) - 1_798_452_000.123) < 0.01)
        #expect(computers[1].isPaired == false && computers[1].id == nil && computers[1].isPhoneControlOn == nil)
        #expect(await backend.routes == ["GET /remote-control/computers"])
    }

    @Test func removesOnlyThisPairing() async throws {
        await backend.answer(204)
        try await backend.server.removePairing("rp_1")
        #expect(await backend.routes == ["DELETE /remote-control/phones/rp_1"])
    }

    @Test func routeReadsMessagesAndPresenceAndContinuesAfterTheLastEvent() async throws {
        let frames = try await backend.server.route(to: "c1").events(after: "41")
        #expect(await backend.requests.last?.value(forHTTPHeaderField: "Last-Event-ID") == "41")
        #expect(await backend.routes == ["GET /remote-control/computers/c1/events"])
        await backend.emit("ready", #"{"resumed":true,"computer_online":false}"#)
        await backend.emit("computer_online")
        try await backend.emit(text: "sealed", from: "c1", id: "42")
        await backend.emit("computer_offline")
        await backend.emit("something_new")
        await backend.emit("closed")
        var seen: [String] = []
        for try await frame in frames {
            switch frame {
            case .computerOnline(let isOnline): seen.append("online \(isOnline)")
            case .message(let id, let body): seen.append("\(id ?? "none") \(String(decoding: body, as: UTF8.self))")
            }
        }
        #expect(seen == ["online false", "online true", "42 sealed", "online false"])
    }

    @Test func routeSendsTheBatchAsTexts() async throws {
        try await backend.server.route(to: "c1").post([Data("one".utf8), Data("two".utf8)])
        #expect(await backend.posted == ["one", "two"])
        #expect(await backend.routes == ["POST /remote-control/computers/c1/commands"])
    }

    @Test(arguments: [
        (403, "remote.not_paired", RelayFailure.removed), (403, "ai_consent.required", .noConsent),
        (409, "remote.offline", .offline), (409, "remote.phone_control_off", .offline),
        (409, "remote.cursor_expired", .eventExpired), (429, "remote.command_rate", .limit),
        (404, "remote.computer_not_found", .refused(code: "remote.computer_not_found")),
    ])
    func eachServerCodeHasItsFailure(_ status: Int, _ code: String, _ failure: RelayFailure) async throws {
        await backend.answer(status, #"{"code":"\#(code)"}"#)
        let route = await backend.server.route(to: "c1")
        await #expect(throws: failure) { try await route.post([Data()]) }
        await backend.failToOpen(with: EventStreamError.status(status, code: code))
        await #expect(throws: failure) { _ = try await route.events(after: nil) }
    }

    /// The computer can have the batch, so the client must say "answer lost" and not "refused".
    @Test func aLostPostIsNotARefusal() async throws {
        let route = await backend.server.route(to: "c1")
        await backend.answer(503, #"{"code":"remote.unavailable"}"#)
        await #expect(throws: URLError.self) { try await route.post([Data()]) }
        await backend.fail(with: ChatFailure.unreachable)
        await #expect(throws: URLError.self) { try await route.post([Data()]) }
    }
}
