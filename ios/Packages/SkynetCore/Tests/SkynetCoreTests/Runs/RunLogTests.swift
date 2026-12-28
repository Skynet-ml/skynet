import Testing

@testable import SkynetCore

func runsLogLine(_ id: Int) -> RunLogLine { RunLogLine(runsJSON(#"{"id":\#(id),"message":"m\#(id)"}"#))! }

struct RunLogTests {
    @Test func repeatedAndLateRowsGoToTheirPlaceOnce() {
        var log = RunLog()
        let dropped1 = log.replace(with: [1, 2, 4].map(runsLogLine))
        #expect(!dropped1)
        log.appendStreamed([2, 4, 3, 6].map(runsLogLine))
        log.appendStreamed([5].map(runsLogLine))
        #expect(log.lines.map(\.id) == [1, 2, 3, 4, 5, 6])
    }

    @Test func theCursorLooksBackForLateRows() {
        var log = RunLog()
        #expect(log.resumeAfter == nil)
        log.appendStreamed([250].map(runsLogLine))
        #expect(log.resumeAfter == nil)
        log.appendStreamed([1000].map(runsLogLine))
        #expect(log.resumeAfter == 700)
    }

    @Test func aDeltaDoesNotMoveTheCursor() {
        var log = RunLog()
        log.appendStreamed([1000].map(runsLogLine))
        log.appendDelta([9000].map(runsLogLine))
        #expect(log.resumeAfter == 700)
    }

    @Test func aWholeLogKeepsNewerStreamedRows() {
        var log = RunLog()
        log.appendStreamed([1, 2, 3, 4].map(runsLogLine))
        let dropped2 = log.replace(with: [1, 2, 3].map(runsLogLine))
        #expect(!dropped2)
        #expect(log.lines.map(\.id) == [1, 2, 3, 4])
    }

    @Test func aLogThatTheServerDeletedGoesAway() {
        var log = RunLog()
        log.appendStreamed([1001, 1002].map(runsLogLine))
        let dropped3 = log.replace(with: [1009].map(runsLogLine))
        #expect(dropped3)
        #expect(log.lines.map(\.id) == [1009])
        let dropped4 = log.replace(with: [])
        #expect(dropped4)
        #expect(log.lines.isEmpty)
        #expect(log.resumeAfter == nil)
    }
}
