import Foundation
import Testing

@testable import Skynet
@testable import SkynetCore

/// A computer behind the relay client. It keeps each command, and a test sends the output.
@MainActor
final class FakeTerminalRelay: ComputerRelay {
    struct Sent {
        let type: RemoteCommandType
        let body: NSDictionary
    }

    var answers: [RemoteCommandType: String] = [
        .terminalList: #"{"terminals": []}"#,
        .terminalOpen: FakeTerminalRelay.output("", to: 0),
    ]
    var failures: [RemoteCommandType: any Error] = [:]
    private(set) var sent: [Sent] = []
    private(set) var topics: [String] = []
    private var follows: [(command: RelayClient.FollowCommand, updates: RelayClient.Updates.Continuation)] = []

    /// The wire form of an output that ends at `end`.
    static func output(
        _ text: String, to end: Int, shell: String = "s1", skipped: Int = 0, modes: String? = nil
    ) -> String {
        var body: [String: Any] = [
            "terminal_id": "t1", "shell_id": shell, "position": end, "data": text, "skipped": skipped,
        ]
        body["modes"] = modes
        let data = try? JSONSerialization.data(withJSONObject: body)
        return String(decoding: data ?? Data(), as: UTF8.self)
    }

    func send(_ command: RemoteCommand, timeout: Duration) async throws -> Data {
        sent.append(Sent(type: command.type, body: try Self.fields(command)))
        if let failure = failures[command.type] { throw failure }
        return Data((answers[command.type] ?? "{}").utf8)
    }

    func follow(_ topic: String, command: @escaping RelayClient.FollowCommand) async -> RelayClient.Updates {
        let (stream, updates) = RelayClient.Updates.makeStream()
        topics.append(topic)
        follows.append((command, updates))
        return stream
    }

    var followCount: Int { follows.count }

    /// The body of the follow command that the relay client sends after this event.
    func follow(after last: String?) async throws -> NSDictionary {
        try Self.fields(try await #require(follows.last).command(last))
    }

    func event(_ body: String) { follows.last?.updates.yield(.event(id: nil, body: Data(body.utf8))) }
    func snapshot(_ body: String) { follows.last?.updates.yield(.snapshot(Data(body.utf8))) }
    func stop(_ failure: RelayFailure) { follows.last?.updates.finish(throwing: failure) }

    private static func fields(_ command: RemoteCommand) throws -> NSDictionary {
        try JSONSerialization.jsonObject(with: command.body) as? NSDictionary ?? [:]
    }
}

@MainActor
@Observable
private final class Connection {
    var state = RelayState.connected
}

@MainActor
@Suite struct ComputerTerminalWireTests {
    private let world = World()
    private let relay = FakeTerminalRelay()
    private let connection = Connection()
    private let link: ComputerTerminalLink
    private let size = ComputerTerminalSize(columns: 80, rows: 24)

    init() {
        let policy = ComputerPolicy(
            highestMode: .supervised, supportedGroups: [.terminal], allowedGroups: [.terminal],
            folders: [.init(id: "f1", name: "web")])
        link = ComputerTerminalLink(
            computerID: World.studio.id, relay: relay, unlock: world.unlock, policy: { policy },
            connection: { [connection] in connection.state })
    }

    /// The events of one reader.
    @MainActor
    private final class Reader {
        private(set) var events: [ComputerTerminalEvent] = []
        private(set) var error: (any Error)?
        private(set) var isDone = false

        init(_ stream: ComputerTerminalLink.Events) {
            Task {
                do { for try await event in stream { events.append(event) } } catch { self.error = error }
                isDone = true
            }
        }
    }

    private func part(_ text: String, _ start: Int, _ end: Int) -> ComputerTerminalOutput {
        .init(start: start, end: end, bytes: Array(text.utf8))
    }

    /// Opens a terminal with old output. The position is then 2.
    private func open() async throws -> Reader {
        relay.answers[.terminalOpen] = FakeTerminalRelay.output("$ ", to: 2)
        try await link.open("t1", size: size)
        let reader = Reader(await link.events(of: "t1", after: nil))
        await waitUntil { relay.followCount == 1 && reader.events.count == 1 }
        return reader
    }

    // MARK: - Commands

    @Test func theListLeavesOutATerminalThatEnded() async throws {
        relay.answers[.terminalList] = """
            {"terminals": [
              {"terminal_id": "t1", "shell_id": "s1", "folder_name": "web", "columns": 80, "rows": 24, "locked": true},
              {"terminal_id": "t2", "shell_id": "s2", "folder_name": "api", "columns": 80, "rows": 24, "locked": true,
               "ended": "shell_ended", "exit_code": 0}]}
            """
        #expect(try await link.list() == [ComputerTerminalInfo(id: "t1", folderName: "web")])
    }

    @Test func aNewTerminalShowsItsFirstOutputAsNewOutput() async throws {
        relay.answers[.terminalOpen] = FakeTerminalRelay.output("$ ", to: 2)
        let info = try await link.start(in: "f1", size: .init(columns: 1, rows: 900))
        #expect(info == ComputerTerminalInfo(id: "t1", folderName: "web"))
        #expect(relay.sent.last?.body == ["folder_id": "f1", "columns": 2, "rows": 300])
        let reader = Reader(await link.events(of: "t1", after: nil))
        await waitUntil { reader.events.count == 2 }
        #expect(reader.events == [.reload(part("", 0, 0)), .output(part("$ ", 0, 2))])
        await waitUntil { relay.followCount == 1 }
        #expect(relay.topics == ["terminal.t1"])
        #expect(try await relay.follow(after: nil) == ["terminal_id": "t1", "position": 2])
        #expect(try await relay.follow(after: "s1:9") == ["terminal_id": "t1", "position": 9])
    }

    @Test func theInputGoesToTheShellThatThePersonSees() async throws {
        await #expect(throws: ComputerTerminalError.notSent) { try await link.send(Array("ls".utf8), to: "t1") }
        _ = try await open()
        try await link.send(Array("שלום\r".utf8), to: "t1")
        #expect(relay.sent.last?.type == .terminalInput)
        #expect(relay.sent.last?.body == ["terminal_id": "t1", "shell_id": "s1", "data": "שלום\r"])
        let count = relay.sent.count
        await #expect(throws: ComputerTerminalError.refused(.other)) { try await link.send([0xFF], to: "t1") }
        #expect(relay.sent.count == count)
        try await link.resize("t1", to: size)
        #expect(relay.sent.last?.body == ["terminal_id": "t1", "columns": 80, "rows": 24])
        try await link.end("t1")
        #expect(relay.sent.last?.type == .terminalEnd && relay.sent.last?.body == ["terminal_id": "t1"])
    }

    @Test(arguments: [
        (RelayFailure.refused(code: "not_found"), ComputerTerminalError.refused(.gone)),
        (.refused(code: "failed", reason: "ended"), .refused(.gone)),
        (.refused(code: "not_allowed"), .refused(.notAllowed)),
        (.refused(code: "failed", reason: "locked"), .refused(.needsOpen)),
        (.refused(code: "failed", reason: "busy"), .refused(.busy)),
        (.refused(code: "failed", reason: "other_shell"), .refused(.otherShell)),
        (.refused(code: "failed", reason: "too_many"), .refused(.tooMany)),
        (.refused(code: "failed", reason: "not_started"), .refused(.other)),
        (.refused(code: "result_unknown"), .answerLost),
        (.answerLost, .answerLost), (.limit, .refused(.tooFast)), (.offline, .notSent),
    ])
    func eachFailureHasItsError(_ failure: RelayFailure, _ error: ComputerTerminalError) async {
        relay.failures[.terminalOpen] = failure
        await #expect(throws: error) { try await link.open("t1", size: size) }
    }

    // MARK: - Output

    @Test func theOutputGoesOnAndNothingShowsTwice() async throws {
        let reader = try await open()
        #expect(reader.events == [.reload(part("$ ", 0, 2))])
        relay.snapshot(FakeTerminalRelay.output("", to: 2))
        relay.event(FakeTerminalRelay.output("é😀", to: 4))
        relay.event(FakeTerminalRelay.output("😀b", to: 5))
        relay.event(FakeTerminalRelay.output("$ é😀b", to: 5))
        relay.event(#"{"type": "terminal.ended", "terminal_id": "t1", "reason": "idle"}"#)
        await waitUntil { reader.events.count == 4 }
        #expect(reader.events.dropFirst() == [.output(part("é😀", 2, 4)), .output(part("b", 4, 5)), .ended(.noInput)])
    }

    @Test func aGapShowsAndSetsTheModesOfTheProgram() async throws {
        let reader = try await open()
        relay.event(FakeTerminalRelay.output("end", to: 103, skipped: 98, modes: "\u{1B}[?2004h"))
        await waitUntil { reader.events.count == 3 }
        #expect(reader.events.dropFirst() == [.skipped(to: 100), .output(part("\u{1B}[?2004hend", 100, 103))])
    }

    @Test func anotherShellReplacesTheScreen() async throws {
        let reader = try await open()
        // The computer started again, and the old position is inside the output of the new shell.
        relay.snapshot(FakeTerminalRelay.output("w", to: 3, shell: "s2"))
        await waitUntil { relay.followCount == 2 }
        #expect(try await relay.follow(after: nil) == ["terminal_id": "t1", "position": 0])
        relay.snapshot(FakeTerminalRelay.output("new", to: 3, shell: "s2"))
        await waitUntil { reader.events.count == 2 }
        #expect(reader.events.last == .reload(part("new", 0, 3)))
        try await link.send([13], to: "t1")
        #expect(relay.sent.last?.body["shell_id"] as? String == "s2")
    }

    @Test func aReaderThatIsThereGoesOnFromItsPosition() async throws {
        _ = try await open()
        try await link.open("t1", size: size)
        #expect(relay.sent.last?.body == ["terminal_id": "t1", "columns": 80, "rows": 24, "position": 2])
        #expect(relay.followCount == 1)
    }

    @Test func aLostConnectionShowsUntilItIsBack() async throws {
        let reader = try await open()
        connection.state = .waiting(.unreachable)
        await waitUntil { reader.events.last == .reconnecting }
        connection.state = .connected
        await waitUntil { reader.events.last == .connected }
        #expect(reader.events.count == 3)
    }

    @Test func aBadOutputAndAStoppedConnectionEndTheReader() async throws {
        let first = try await open()
        relay.event("{}")
        await waitUntil { first.isDone }
        #expect(first.error as? ComputerTerminalError == .answerLost)
        let second = Reader(await link.events(of: "t1", after: 2))
        await waitUntil { relay.followCount == 2 }
        relay.stop(.removed)
        await waitUntil { second.isDone }
        #expect(second.error as? ComputerTerminalError == .notSent)
    }
}
