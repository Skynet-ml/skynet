#if DEVELOPMENT
import Foundation
import SkynetCore
import Testing
@testable import Skynet
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

@Suite struct MeasurementTests {
    @Test func theFixtureIsAlwaysTheSame() {
        let fixture = MeasurementFixture()
        #expect(fixture.messages.count == 300)
        #expect(fixture.messages == MeasurementFixture().messages)
        #expect(fixture.answer == MeasurementFixture().answer)
        #expect(fixture.answer.count > 3000)
        #expect(fixture.messages.contains { $0.role == .tool })
    }

    @Test func theReplayGivesTheFullAnswerInSteps() async throws {
        let answer = MeasurementFixture().answer
        let request = URLRequest(url: try #require(URL(string: "https://example.com")))
        var chunks: [String] = []
        for try await event in try await ReplayConnection(answer: answer, interval: .zero).open(request) {
            #expect(event.name == "message_patch")
            chunks.append(try JSONDecoder().decode(ReplayConnection.Patch.self, from: Data(event.data.utf8)).chunk)
        }
        #expect(chunks.count > 100)
        #expect(chunks.joined() == answer)
    }

    @Test func splitsMarkdownAndKeepsAnOpenCodeBlock() {
        #expect(MarkdownBlock.split("## T\n\na\nb\n- c\n```py\nx\n\n- y\n```\nd\n```\nz") == [
            .heading("T"), .paragraph("a\nb\n• c"), .code("x\n\n- y"), .paragraph("d"), .code("z"),
        ])
    }

    @Test func theFrameLogSkipsPauses() {
        var log = FrameLog()
        for time in [0, 0.25, 0.5] { log.record(at: time) }
        #expect(log.framesPerSecond == nil)
        log.pause()
        for time in [9, 9.25, 9.75] { log.record(at: time) }
        #expect(log.longestGap == 0.5)
        #expect(log.framesPerSecond == 3.2)
    }

    @Test func theLimitsOfTheIssue() {
        #expect(MeasurementLimits.passesOpen(seconds: 0.99) && !MeasurementLimits.passesOpen(seconds: 1))
        #expect(MeasurementLimits.passesHang(seconds: 0.25) && !MeasurementLimits.passesHang(seconds: 0.26))
        #expect(MeasurementLimits.passesScroll(framesPerSecond: 108, displayRate: 120))
        #expect(!MeasurementLimits.passesScroll(framesPerSecond: 100, displayRate: 120))
        #expect(MeasurementLimits.passesMemory(growth: 0) && !MeasurementLimits.passesMemory(growth: 20_000_000))
    }
}
#endif
