import Foundation
import SkynetCore
import Testing
@testable import Skynet

@MainActor @Suite struct ContentReportTests {
    private let server = ConsentServer()

    private func report() async throws -> ContentReportModel {
        ContentReportModel(target: ContentReportTarget(messageID: 42), client: try await server.signedInClient())
    }

    private func body() async throws -> [String: Any] {
        let data = try #require(await server.bodies.last)
        return try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    @Test func aReportNeedsAReason() async throws {
        let report = try await report()
        #expect(!report.canSend)
        await report.send()
        #expect(await server.calls.isEmpty)
    }

    @Test func aReportSendsTheIdTheReasonAndTheNote() async throws {
        await server.set(ConsentServer.report, (204, ""))
        let report = try await report()
        report.reason = .harmful
        report.note = "  It is wrong.\n"
        await report.send()
        #expect(report.isSent)
        #expect(!report.canSend)
        #expect(await server.calls == [ConsentServer.report])
        let body = try await body()
        #expect(body["message_id"] as? Int == 42)
        #expect(body["reason"] as? String == "harmful")
        #expect(body["note"] as? String == "It is wrong.")
    }

    @Test func anEmptyNoteIsLeftOutAndALongOneIsCut() async throws {
        await server.set(ConsentServer.report, (204, ""))
        let empty = try await report()
        empty.reason = .other
        empty.note = "  "
        await empty.send()
        #expect(try await body()["note"] == nil)
        let long = try await report()
        long.reason = .other
        long.note = String(repeating: "👩‍💻", count: ContentReportModel.noteLimit)
        await long.send()
        #expect((try await body()["note"] as? String)?.unicodeScalars.count == ContentReportModel.noteLimit)
    }

    @Test(arguments: [
        ((404, #"{"code": "content_reports.message_not_found"}"#), "mobile.report.not_found"),
        ((429, #"{"code": "rate_limit.exceeded"}"#), "mobile.report.too_many"),
        ((500, "Add funds"), "errors.server"),
        (nil, "errors.network"),
    ] as [((Int, String)?, String)])
    func aFailureKeepsTheFormAndShowsNoTextOfTheServer(answer: (Int, String)?, key: String) async throws {
        await server.set(ConsentServer.report, answer)
        let report = try await report()
        report.reason = .offensive
        report.note = "kept"
        await report.send()
        #expect(report.failureKey == key)
        #expect(report.note == "kept")
        #expect(report.canSend)
        await server.set(ConsentServer.report, (204, ""))
        await report.send()
        #expect(report.isSent)
        #expect(report.failureKey == nil)
    }

    @Test func aDoubleTapSendsOneReport() async throws {
        await server.hold(ConsentServer.report)
        let report = try await report()
        report.reason = .inaccurate
        let first = Task { await report.send() }
        await server.waitForHeld(ConsentServer.report, 1)
        await report.send()
        await server.answer(ConsentServer.report, number: 0, (204, ""))
        await first.value
        #expect(await server.calls == [ConsentServer.report])
        #expect(report.isSent)
    }

    @Test func eachReasonHasATextKey() {
        #expect(ContentReportReason.allCases.map(\.textKey) == [
            "mobile.report.harmful", "mobile.report.offensive", "mobile.report.inaccurate", "mobile.report.other",
        ])
    }
}
