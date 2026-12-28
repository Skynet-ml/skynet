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
        var resumable = false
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
            #"{"optimization_id":"\#($0.id)","name":"Run \#($0.id)","status":"\#($0.status)","pausable":\#($0.pausable),"resumable":\#($0.resumable),"username":"\#($0.username)","role":\#($0.role.map { "\"\($0)\"" } ?? "null")}"#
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
        // A refresh starts the list again at its first page.
        await model.refresh()
        #expect(ids(model) == Array((new + old).prefix(25)))
        while !model.state.hasAllRuns {
            model.loadMore()
            await runsEventually("load ends") { !model.state.isLoading }
        }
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
            model.loadMore(automatic: true)
            try? await Task.sleep(for: .milliseconds(3))
        }
        await runsEventually("the load failed") { model.state.failure != nil && clock.sleeps == [1] }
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

    /// The answers of the person: to the first question, and to the one after a refusal.
    @Test(arguments: [[false], [true, false], [true, true]])
    func aResumeNeedsTheConsent(answers: [Bool]) async {
        let table = RunsFakeTable(2)
        (table.rows[0].status, table.rows[0].resumable) = ("paused", true)
        var asked: [Bool] = []
        server.answer = { request in
            guard request.method == .post else { return table.answer(request) }
            guard asked.count == 2 else { return .error(403, "ai_consent.required") }
            (table.rows[0].status, table.rows[0].resumable) = ("pending", false)
            return .ok(#"{"optimization_id":"r0","status":"pending"}"#)
        }
        let model = RunListModel(connection: server, me: "dana", pace: clock.pace)
        model.requireConsent = { wasRefused in
            asked.append(wasRefused)
            return answers[asked.count - 1]
        }
        await model.refresh()
        await model.confirm(.init(run: model.state.runs[0], control: .resume))
        #expect(asked == Array([false, true].prefix(answers.count)))
        #expect(server.requests.filter { $0.hasPrefix("POST") }.count == answers.filter { $0 }.count)
        #expect(model.state.runs[0].status == (answers == [true, true] ? .pending : .paused))
        #expect(model.state.notice == nil)
        #expect(model.state.busyRunID == nil)
    }

    // MARK: Long lists

    private func tick(_ ids: [String]) -> String {
        let entries = ids.map { #"{"optimization_id":"\#($0)","status":"running","name":"Run \#($0)"}"# }
        return #"{"active_jobs":[\#(entries.joined(separator: ","))]}"#
    }

    /// Loads all runs with a search, as a person can, and clears the search.
    private func longList(_ table: RunsFakeTable) async -> RunListModel {
        let model = model(table)
        model.start()
        await runsEventually("first page") { !model.state.isLoading }
        model.setSearch("nothing has this name")
        await runsEventually("all runs") { model.state.hasAllRuns && !model.state.isLoading }
        model.setSearch("")
        return model
    }

    /// Sends the first tick of a stream and waits for the reload that it asks for. The reload is a part of
    /// each start, so a test that counts requests must not count from the middle of it.
    private func followFirstTick(_ model: RunListModel, _ ids: [String]) async {
        await runsEventually("stream") { server.open("/optimizations/stream").count == 1 }
        let count = server.requests.count
        server.streams[0].send("message", tick(ids))
        await runsEventually("reload after the first tick") { server.requests.count > count && !model.state.isLoading }
    }

    @Test func aQuietReloadOfALongListReadsOnlyItsHead() async {
        let table = RunsFakeTable(1000)
        table.rows[0].status = "running"
        let model = await longList(table)
        await followFirstTick(model, ["r0"])
        let count = server.requests.count
        table.rows.insert(.init(id: "new"), at: 0)
        table.rows[1].pausable = true
        clock.time.advance(11)
        server.streams[0].send("message", tick(["r0"]))
        await runsEventually("reload") { ids(model).first == "new" && !model.state.isLoading }
        #expect(server.requests.count == count + 1)
        #expect(ids(model).sorted() == table.rows.map(\.id).sorted())
        #expect(model.state.held.map(\.id) == table.rows.map(\.id))
        #expect(model.state.hasAllRuns)
        model.stop()
    }

    /// Holds the answer of the next request back. The server made the answer before the gate opens.
    private func holdNextAnswer(of table: RunsFakeTable) -> RunsGate {
        let gate = RunsGate()
        server.answer = { request in
            let answer = table.answer(request)
            if !gate.isReached { await gate.pass() }
            return answer
        }
        return gate
    }

    @Test func ticksDuringAReloadAskOneMoreTime() async {
        let table = RunsFakeTable(3)
        table.rows[0].status = "running"
        let model = model(table)
        model.start()
        await followFirstTick(model, ["r0"])
        let gate = holdNextAnswer(of: table)
        let count = server.requests.count
        clock.time.advance(11)
        server.streams[0].send("message", tick(["r0"]))
        await runsEventually("slow reload") { gate.isReached }
        table.rows.insert(.init(id: "new"), at: 0)
        clock.time.advance(11)
        for _ in 0..<5 { server.streams[0].send("message", tick(["r0"])) }
        // This tick changes a row, so the test sees that the model has read all of them.
        server.streams[0].send("message", tick(["r0"]).replacing("running", with: "validating"))
        await runsEventually("ticks") { model.state.held[0].status == .validating }
        #expect(server.requests.count == count + 1)
        gate.open()
        await runsEventually("new run") { ids(model).first == "new" && !model.state.isLoading }
        await runsSettle()
        #expect(server.requests.count == count + 2)
        model.stop()
    }

    @Test func aSlowAnswerHidesANewRunOnlyUntilTheNextQuietReload() async {
        let table = RunsFakeTable(3)
        table.rows[0].status = "running"
        let model = model(table)
        model.start()
        await followFirstTick(model, ["r0"])
        let gate = holdNextAnswer(of: table)
        clock.time.advance(11)
        server.streams[0].send("message", tick(["r0"]))
        await runsEventually("slow reload") { gate.isReached }
        table.rows.insert(.init(id: "new"), at: 0)
        clock.time.advance(11)
        gate.open()
        await runsEventually("old answer") { !model.state.isLoading }
        #expect(ids(model).first == "r0")
        // The pause counts from the end of a load, so a slow server gets no requests one after the other.
        clock.time.advance(10)
        server.streams[0].send("message", tick(["r0"]))
        await runsEventually("new run") { ids(model).first == "new" }
        model.stop()
    }

    @Test func anOldRunThatEndsShowsItsEnd() async {
        let table = RunsFakeTable(400)
        table.rows[0].status = "running"
        table.rows[300].status = "running"
        let model = await longList(table)
        await followFirstTick(model, ["r0", "r300"])
        let count = server.requests.count
        table.rows[300].status = "failed"
        server.streams[0].send("message", tick(["r0"]))
        await runsEventually("ended") { model.state.held[300].status == .failed }
        #expect(server.requests.count <= count + 2)
        #expect(model.state.held.map(\.id) == table.rows.map(\.id))
        model.stop()
    }

    @Test func aRunThatLeftTheOldPagesMakesNoGapAndNoRepeat() async {
        let table = RunsFakeTable(200)
        table.rows[0].status = "running"
        let model = await longList(table)
        await runsEventually("stream") { server.open("/optimizations/stream").count == 1 }
        table.rows.remove(at: 150)
        server.streams[0].send("message", tick(["r0"]))
        await runsEventually("shorter") { !model.state.hasAllRuns && !model.state.isLoading }
        #expect(model.state.held.map(\.id) == Array(table.rows.prefix(50)).map(\.id))
        while !model.state.hasAllRuns {
            model.loadMore(automatic: true)
            await runsEventually("page") { !model.state.isLoading }
        }
        #expect(model.state.held.map(\.id) == table.rows.map(\.id))
        model.stop()
    }

    @Test func manyNewRunsStartTheListAgain() async {
        let table = RunsFakeTable(200)
        table.rows[0].status = "running"
        let model = await longList(table)
        await runsEventually("stream") { server.open("/optimizations/stream").count == 1 }
        table.rows.insert(contentsOf: (0..<70).map { .init(id: "new\($0)") }, at: 0)
        server.streams[0].send("message", tick(["r0"]))
        await runsEventually("new head") { model.state.held.first?.id == "new0" && !model.state.isLoading }
        #expect(model.state.held.map(\.id) == Array(table.rows.prefix(model.state.held.count)).map(\.id))
        #expect(!model.state.hasAllRuns)
        model.stop()
    }

    @Test func aControlOfAnOldRunShowsItsNewState() async {
        let table = RunsFakeTable(400)
        table.rows[300].status = "running"
        let model = await longList(table)
        server.answer = { request in
            guard request.method == .post else { return table.answer(request) }
            table.rows[300].status = "cancelled"
            return .ok("{}")
        }
        let count = server.requests.count
        await model.confirm(.init(run: model.state.held[300], control: .cancel))
        #expect(model.state.held[300].status == .cancelled)
        #expect(server.requests.count <= count + 3)
        model.stop()
    }

    // MARK: A failed older page

    @Test func aFailedOlderPageWaitsForThePerson() async {
        let table = RunsFakeTable(60)
        table.rows[0].status = "running"
        let model = model(table)
        model.start()
        await runsEventually("stream") { server.open("/optimizations/stream").count == 1 }
        server.answer = { $0.target.contains("offset=0") ? table.answer($0) : .error(500, "x") }
        model.loadMore(automatic: true)
        await runsEventually("failed") { model.state.olderFailed }
        let count = server.requests.count
        model.loadMore(automatic: true)
        clock.time.advance(11)
        server.streams[0].send("message", tick(["r0"]))
        await runsEventually("quiet reload") { model.state.failure == nil }
        model.loadMore(automatic: true)
        await runsSettle()
        #expect(model.state.olderFailed)
        #expect(server.requests.dropFirst(count).allSatisfy { $0.contains("offset=0") })

        server.answer = { table.answer($0) }
        model.loadMore()
        #expect(!model.state.olderFailed)
        await runsEventually("older page") { model.state.held.count > 25 }
        model.stop()
    }

    @Test(arguments: [false, true])
    func aRefreshOrTheNetworkAllowsTheOlderPageAgain(isNetwork: Bool) async {
        let table = RunsFakeTable(60)
        let model = model(table)
        model.start()
        await runsEventually("first page") { model.state.held.count == 25 }
        table.isOnline = false
        model.loadMore(automatic: true)
        await runsEventually("failed") { model.state.olderFailed }
        await model.refresh()
        #expect(model.state.olderFailed)
        table.isOnline = true
        if isNetwork {
            model.networkChanged(isOnline: false)
            model.networkChanged(isOnline: true)
        } else {
            await model.refresh()
        }
        await runsEventually("allowed") { !model.state.olderFailed && !model.state.isLoading }
        model.loadMore(automatic: true)
        await runsEventually("older page") { model.state.held.count > 25 }
        model.stop()
    }

    @Test func anOlderPageGoesOnAfterTheBackground() async {
        let table = RunsFakeTable(60)
        let model = model(table)
        model.start()
        await runsEventually("first page") { model.state.held.count == 25 }
        let gate = RunsGate()
        server.answer = { request in
            if !request.target.contains("offset=0") { await gate.pass() }
            return table.answer(request)
        }
        model.loadMore(automatic: true)
        await runsEventually("asked") { gate.isReached }
        // The row stays on the screen, so it does not ask a second time.
        model.stop()
        gate.open()
        model.start()
        await runsEventually("older page") { model.state.held.count > 25 }
        model.stop()
    }

    @Test func aSearchStopsAtAFailedPage() async {
        let table = RunsFakeTable(120)
        let model = model(table)
        await model.refresh()
        server.answer = { $0.target.contains("offset=0") ? table.answer($0) : .error(500, "x") }
        model.setSearch("r119")
        await runsEventually("failed") { model.state.olderFailed && !model.state.isLoading }
        let count = server.requests.count
        model.setSearch("r11")
        await runsSettle()
        #expect(server.requests.count == count)
        server.answer = { table.answer($0) }
        model.loadMore()
        await runsEventually("complete") { model.state.hasAllRuns }
        #expect(ids(model).count == 11)
    }
}
