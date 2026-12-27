import Foundation
import Testing

@testable import SkynetCore

/// The list route of the server: newest first, one status filter, offset pages.
@MainActor
final class RunsFakeTable {
    struct Row {
        var id: String
        var status = "success"
        var role: String?
        var pausable = false
        var username = "dana"
    }

    var rows: [Row]
    var isOnline = true

    init(_ count: Int) {
        rows = (0..<count).map { Row(id: "r\($0)") }
    }

    func answer(_ request: RunsRequest) -> RunsResponse? {
        guard isOnline else { return nil }
        let query = URLComponents(string: request.target)!.queryItems ?? []
        func value(_ name: String) -> String? { query.first { $0.name == name }?.value }
        let limit = min(50, Int(value("limit")!)!)
        let offset = Int(value("offset")!)!
        let all = rows.filter { value("status") == nil || $0.status == value("status") }
        let items = all.dropFirst(offset).prefix(limit).map {
            #"{"optimization_id":"\#($0.id)","name":"Run \#($0.id)","status":"\#($0.status)","pausable":\#($0.pausable),"username":"\#($0.username)","role":\#($0.role.map { "\"\($0)\"" } ?? "null")}"#
        }
        return .ok(#"{"items":[\#(items.joined(separator: ","))],"total":\#(all.count),"limit":\#(limit),"offset":\#(offset)}"#)
    }
}

@MainActor
struct RunListModelTests {
    let server = FakeRunsServer()
    let clock = RunsFakeClock()

    private func model(_ table: RunsFakeTable) -> RunListModel {
        server.answer = { table.answer($0) }
        return RunListModel(connection: server, me: "dana", pace: clock.pace)
    }

    private func ids(_ model: RunListModel) -> [String] { model.state.runs.map(\.id) }

    @Test(arguments: [1, 3, 30])
    func pagesHaveNoRepeatWhenNewRunsArrive(newRuns: Int) async {
        let table = RunsFakeTable(60)
        let model = model(table)
        await model.refresh()
        #expect(model.state.runs.count == 25)
        let new = (0..<newRuns).map { "new\($0)" }
        table.rows.insert(contentsOf: new.map { .init(id: $0) }, at: 0)
        while !model.state.hasAllRuns {
            model.loadMore()
            await runsEventually("load ends") { !model.state.isLoading }
        }
        let old = (0..<60).map { "r\($0)" }
        #expect(ids(model).filter { $0.hasPrefix("r") } == old)
        #expect(Set(ids(model)).count == ids(model).count)
        await model.refresh()
        #expect(ids(model) == new + old)
    }

    @Test func aRemovedRunMakesNoGap() async {
        let table = RunsFakeTable(60)
        let model = model(table)
        await model.refresh()
        table.rows.removeFirst(3)
        model.loadMore()
        await runsEventually("more runs") { model.state.runs.count > 25 }
        #expect(ids(model) == (3..<(3 + model.state.runs.count)).map { "r\($0)" })
    }

    @Test func theRequestNamesThePersonAndNeverAsksForSharedRuns() async {
        let table = RunsFakeTable(2)
        table.rows.append(.init(id: "shared", role: "editor", username: "noa"))
        table.rows.append(.init(id: "other", username: "noa"))
        let model = model(table)
        await model.refresh()
        #expect(server.requests == ["GET /optimizations?limit=25&offset=0&username=dana"])
        #expect(ids(model) == ["r0", "r1"])
    }

    @Test func theFilterGoesToTheServer() async {
        let table = RunsFakeTable(40)
        table.rows[39].status = "failed"
        let model = model(table)
        await model.refresh()
        model.setFilter(.failed)
        await runsEventually("filtered") { ids(model) == ["r39"] && !model.state.isLoading }
        #expect(server.requests.last?.contains("status=failed") == true)
    }

    @Test func aLateAnswerOfAnOldFilterIsDropped() async {
        let table = RunsFakeTable(3)
        table.rows[2].status = "failed"
        let gate = RunsGate()
        server.answer = { request in
            let answer = table.answer(request)
            if !request.target.contains("status=") { await gate.pass() }
            return answer
        }
        let model = RunListModel(connection: server, me: "dana", pace: clock.pace)
        model.start()
        await runsEventually("first request") { gate.isReached }
        model.setFilter(.failed)
        await runsEventually("filtered") { ids(model) == ["r2"] }
        gate.open()
        await runsSettle()
        #expect(model.state.held.map(\.id) == ["r2"])
    }

    @Test func aSearchReadsTheRestOfTheList() async {
        let model = model(RunsFakeTable(120))
        await model.refresh()
        model.setSearch("RUN R119")
        await runsEventually("found") { ids(model) == ["r119"] }
        await runsEventually("complete") { model.state.hasAllRuns }
        model.setSearch("  ")
        #expect(model.state.runs.count == 120)
    }

    @Test func theListFollowsActiveRuns() async {
        let table = RunsFakeTable(3)
        table.rows[0].status = "running"
        let model = model(table)
        model.start()
        await runsEventually("stream") { server.open("/optimizations/stream").count == 1 }
        let tick = #"{"active_jobs":[{"optimization_id":"r0","status":"running","name":"Run r0"}],"active_count":1}"#
        server.streams[0].send("message", tick)
        await runsEventually("reload after the first tick") { server.requests.count == 2 }
        await runsEventually("load ends") { !model.state.isLoading }
        server.streams[0].send("message", tick)
        await runsSettle()
        #expect(server.requests.count == 2)
        table.rows[0].pausable = true
        clock.time.advance(11)
        server.streams[0].send("message", tick)
        await runsEventually("quiet reload") { model.state.runs[0].controls.contains(.pause) }
        table.rows[0].status = "success"
        server.streams[0].send("idle", #"{"active_count":0}"#)
        await runsEventually("ended") { model.state.runs[0].status == .success }
        model.stop()
        await runsEventually("closed") { server.open("stream").isEmpty }
    }

    @Test func activeRunsDoNotRepeatAFailedLoad() async {
        let table = RunsFakeTable(30)
        table.rows[0].status = "running"
        let model = model(table)
        model.start()
        await runsEventually("stream") { server.open("/optimizations/stream").count == 1 }
        server.answer = { _ in .error(500, "x") }
        for number in 0..<20 {
            let entry = #"{"optimization_id":"r0","status":"running","name":"n\#(number)"}"#
            server.streams[0].send("message", #"{"active_jobs":[\#(entry)]}"#)
            model.loadMore()
            try? await Task.sleep(for: .milliseconds(3))
        }
        await runsSettle()
        #expect(server.requests.count == 2)
        #expect(clock.sleeps == [1])
        server.answer = { table.answer($0) }
        clock.wake()
        await runsEventually("repaired") { !model.state.isStale && !model.state.isLoading }
        model.stop()
    }

    @Test func aStreamThatGoesIdleAtOnceWaitsLongerEachTime() async {
        let table = RunsFakeTable(1)
        table.rows[0].status = "running"
        let model = model(table)
        server.onStream = {
            $0.send("message", #"{"active_jobs":[]}"#)
            $0.send("idle", "{}")
            $0.drop()
        }
        model.start()
        for number in 1...4 {
            await runsEventually("sleep \(number)") { clock.sleeps.count == number }
            clock.wake()
        }
        #expect(clock.sleeps.prefix(4) == [1, 2, 4, 8])
        #expect(server.requests.count <= 11)
        model.stop()
    }

    @Test func offlineKeepsTheRunsAndTurnsControlsOff() async {
        let table = RunsFakeTable(2)
        table.rows[0].status = "running"
        let model = model(table)
        await model.refresh()
        #expect(model.state.controls(for: model.state.runs[0]) == [.cancel])
        table.isOnline = false
        await model.refresh()
        #expect(ids(model) == ["r0", "r1"])
        #expect(model.state.phase == .ready)
        #expect(model.state.isOffline)
        #expect(model.state.controls(for: model.state.runs[0]).isEmpty)
    }

    @Test func aFailedFirstLoadCanTryAgain() async {
        let table = RunsFakeTable(1)
        table.isOnline = false
        let model = model(table)
        await model.refresh()
        #expect(model.state.phase == .failed(.unreachable))
        table.isOnline = true
        await model.refresh()
        #expect(model.state.phase == .ready)
        #expect(!model.state.isOffline)
    }

    @Test func aControlNeedsConfirmationAndReloads() async {
        let table = RunsFakeTable(2)
        table.rows[0].status = "running"
        server.answer = { request in
            if request.method == .post {
                table.rows[0].status = "cancelled"
                return .ok(#"{"optimization_id":"r0","status":"cancelled"}"#)
            }
            return table.answer(request)
        }
        let model = RunListModel(connection: server, me: "dana", pace: clock.pace)
        await model.refresh()
        model.ask(.pause, for: model.state.runs[0])
        #expect(model.state.prompt == nil)
        model.ask(.cancel, for: model.state.runs[0])
        let prompt = model.state.prompt!
        #expect(prompt.control == .cancel)
        // The dialog clears the prompt when it closes, also after a confirmation.
        model.dismissPrompt()
        #expect(!server.requests.contains { $0.hasPrefix("POST") })
        await model.confirm(prompt)
        #expect(server.requests.contains("POST /optimizations/r0/cancel"))
        #expect(model.state.runs[0].status == .cancelled)
        #expect(model.state.busyRunID == nil)
        #expect(model.state.notice == nil)
    }
}
