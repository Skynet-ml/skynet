import Foundation

/// The requests of the Runs feature. It is an actor so that a large answer decodes away from the main thread.
actor RunsClient {
    /// The server's largest page of the run list.
    static let largestPage = 50
    private static let candidatePage = 500

    private let connection: any RunsConnection
    private let me: String

    init(connection: any RunsConnection, me: String) {
        self.connection = connection
        self.me = me
    }

    /// The name filter matters only for an administrator, who otherwise gets the runs of all people.
    /// `include_shared` stays out, so the server leaves out shared runs.
    func runs(status: RunStatus?, limit: Int, offset: Int) async throws -> RunPage {
        let json = try await get(
            ["optimizations"],
            [("limit", "\(limit)"), ("offset", "\(offset)"), ("status", status?.rawValue), ("username", me)])
        return try RunPage(json, offset: offset)
    }

    func run(_ id: String, sinceProgress: Int? = nil, sinceLog: Int? = nil) async throws -> RunDetailAnswer {
        try RunDetailAnswer(
            await get(
                ["optimizations", id],
                [("since_progress", sinceProgress.map(String.init)), ("since_log", sinceLog.map(String.init))]))
    }

    /// Reads all pages. A live run can repeat a candidate on two pages, so the newest copy wins.
    func candidates(_ id: String) async throws -> [RunCandidate] {
        var order: [String] = []
        var byID: [String: RunCandidate] = [:]
        var offset = 0
        while true {
            let json = try await get(
                ["optimizations", id, "candidates"], [("limit", "\(Self.candidatePage)"), ("offset", "\(offset)")])
            guard json["candidates"].isArray else { throw RunFailure.unreadable }
            for candidate in json["candidates"].array.compactMap({ RunCandidate($0) }) {
                if byID.updateValue(candidate, forKey: candidate.id) == nil { order.append(candidate.id) }
            }
            let next = json["next_offset"].int ?? offset
            guard json["has_more"].bool == true, next > offset else { return order.compactMap { byID[$0] } }
            offset = next
        }
    }

    func usage(_ id: String) async throws -> RunUsage {
        try RunUsage(await get(["optimizations", id, "usage"]))
    }

    func files(_ id: String, changes: [RunFileChange]) async throws -> RunFiles {
        try RunFiles(tree: await get(["optimizations", id, "repository", "tree"]), changes: changes)
    }

    func file(_ id: String, _ file: RunFiles.File) async throws -> RunFileContent {
        if file.change?.isBinary == true { return .binary }
        if let change = file.change, change.kind == .added {
            return RunPatch.apply(change, to: "").map { .text($0) } ?? .changeDoesNotFit
        }
        let path = file.change?.oldPath ?? file.path
        let json = try await get(["optimizations", id, "repository", "file"], [("path", path)])
        return RunFileContent(json, change: file.change)
    }

    func send(_ control: RunControl, to id: String) async throws {
        _ = try await answer(RunsRequest(.post, ["optimizations", id, control.rawValue]))
    }

    /// The person's active runs, about every 3 seconds. The server closes it when no run is active.
    func activeRuns() async throws -> AsyncThrowingStream<RunListEvent, any Error> {
        try await stream(RunsRequest(.get, ["optimizations", "stream"])) { event in
            switch event.name {
            case "message":
                let json = try? RunJSON(data: event.data)
                return .active(json?["active_jobs"].array.compactMap { RunListEvent.Entry($0) } ?? [])
            case "idle": return .idle
            default: return nil
            }
        }
    }

    /// The state of one run, about every 2 seconds, until the run is final.
    func updates(_ id: String) async throws -> AsyncThrowingStream<RunUpdateEvent, any Error> {
        try await stream(RunsRequest(.get, ["optimizations", id, "stream"])) { event in
            switch event.name {
            // A tick that cannot be read still says that something can be new: load the run.
            case "message":
                guard let json = try? RunJSON(data: event.data), let tick = RunTick(json) else { return .unreadable }
                return .tick(tick)
            case "done", "error": return .ended
            default: return nil
            }
        }
    }

    func log(_ id: String, after: Int?) async throws -> AsyncThrowingStream<RunLogEvent, any Error> {
        let request = RunsRequest(
            .get, ["optimizations", id, "logs", "stream"], query: [("after_id", after.map(String.init))])
        return try await stream(request) { event in
            switch event.name {
            case "logs":
                // A lost batch would leave a gap, so a batch that cannot be read breaks the stream.
                return .lines(try RunJSON(data: event.data)["entries"].array.compactMap { RunLogLine($0) })
            case "done", "error": return .ended
            default: return nil
            }
        }
    }

    private func get(_ path: [String], _ query: [(String, String?)] = []) async throws -> RunJSON {
        try RunJSON(data: try await answer(RunsRequest(.get, path, query: query)))
    }

    private func answer(_ request: RunsRequest) async throws -> Data {
        let response = try await connection.send(request)
        guard (200..<300).contains(response.status) else {
            throw RunFailure(status: response.status, body: response.body)
        }
        return response.body
    }

    private func stream<Event: Sendable>(
        _ request: RunsRequest, _ read: @escaping @Sendable (RunsServerEvent) throws -> Event?
    ) async throws -> AsyncThrowingStream<Event, any Error> {
        let events = try await connection.events(request)
        return AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    for try await event in events {
                        if let value = try read(event) { continuation.yield(value) }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}

enum RunListEvent: Sendable, Equatable {
    struct Entry: Sendable, Equatable {
        let id: String
        let status: RunStatus
        let name: String?

        init?(_ json: RunJSON) {
            guard let id = json["optimization_id"].string, let status = json["status"].string else { return nil }
            self.id = id
            self.status = RunStatus(status)
            name = json["name"].string
        }
    }

    case active([Entry])
    case idle
}

enum RunUpdateEvent: Sendable, Equatable {
    case tick(RunTick)
    case unreadable
    case ended
}

enum RunLogEvent: Sendable, Equatable {
    case lines([RunLogLine])
    case ended
}
