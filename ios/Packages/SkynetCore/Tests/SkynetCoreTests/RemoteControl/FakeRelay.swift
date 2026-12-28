import Foundation

@testable import SkynetCore

/// The server and the computer in one. It keeps a log for each topic and a log of frames.
final class FakeRelay: RemoteRoute, @unchecked Sendable {
    private let lock = NSLock()
    private var stream: AsyncThrowingStream<RelayFrame, any Error>.Continuation?
    private var frames: [RelayFrame] = []
    private var messages: [Data: (session: Int, message: RelayMessage)] = [:]
    private var sealed: [Data: (session: Int, command: RelayCommand)] = [:]
    private var logs: [String: [String]] = [:]
    private var oldestID: [String: Int] = [:]
    private var followed: Set<String> = []
    private var session = 0
    private var nextSession = 0
    private var firstFrame = 0
    private var results: [String: Data] = [:]
    private var logPosts: [[RelayCommand]] = []
    private var logOpenedAfter: [String?] = []
    private var logRuns: [String] = []
    private var logEndedSessions: [Int] = []
    private var logHeld = 0

    var posts: [[RelayCommand]] { lock.withLock { logPosts } }
    var openedAfter: [String?] { lock.withLock { logOpenedAfter } }
    var runs: [String] { lock.withLock { logRuns } }
    var endedSessions: [Int] { lock.withLock { logEndedSessions } }
    /// The posts since the last change of `hold`.
    var held: Int { lock.withLock { logHeld } }

    /// Throw these for the next calls, one for each call.
    var openErrors: [any Error] = []
    var postErrors: [any Error] = []
    var startError: RelayFailure?
    var isSilent = false
    var losesAnswers = false
    var lifetime = Duration.seconds(24 * 60 * 60)
    /// Decides on a batch before the computer gets it.
    var check: ([RelayCommand]) -> RelayFailure? = { _ in nil }
    /// Holds a batch before the server gets it.
    var hold: @Sendable () async -> Void = {} {
        didSet { isHolding = true; logHeld = 0 }
    }
    private var isHolding = false
    var refuse: (RelayCommand) -> RelayFailure? = { _ in nil }

    var sessionCount: Int { lock.withLock { nextSession } }
    var commands: [RelayCommand] { lock.withLock { logPosts.flatMap { $0 } } }

    // MARK: Route

    func events(after lastEventID: String?) async throws -> AsyncThrowingStream<RelayFrame, any Error> {
        try lock.withLock {
            logOpenedAfter.append(lastEventID)
            if !openErrors.isEmpty { throw openErrors.removeFirst() }
            let start = lastEventID.flatMap(Int.init).map { $0 + 1 } ?? firstFrame
            if start < firstFrame { throw RelayFailure.eventExpired }
            let (new, continuation) = AsyncThrowingStream<RelayFrame, any Error>.makeStream()
            // One frame more than asked, as a careless route does.
            for frame in frames.dropFirst(max(firstFrame, start - 1)) { continuation.yield(frame) }
            stream = continuation
            return new
        }
    }

    func post(_ batch: [Data]) async throws {
        let hold = lock.withLock {
            if isHolding { logHeld += 1 }
            return self.hold
        }
        await hold()
        try lock.withLock {
            if batch.count == 1, let text = String(data: batch[0], encoding: .utf8), text.hasPrefix("hello ") {
                if !postErrors.isEmpty { throw postErrors.removeFirst() }
                session = Int(text.dropFirst(6))!
                followed = []
                if !isSilent { emit(.ready(lifetime: lifetime)) }
                return
            }
            let commands = batch.compactMap { sealed[$0] }
            logPosts.append(commands.map(\.command))
            if let failure = check(commands.map(\.command)) { throw failure }
            for item in commands where item.session == session { run(item.command) }
            if !postErrors.isEmpty { throw postErrors.removeFirst() }
        }
    }

    // MARK: Computer

    private func run(_ command: RelayCommand) {
        if let failure = refuse(command) {
            emit(.refusal(commandID: command.id, failure: failure))
            return
        }
        if command.type == "follow" {
            let parts = String(decoding: command.body, as: UTF8.self).split(separator: "@", omittingEmptySubsequences: false)
            follow(String(parts[0]), after: Int(parts[1]))
        } else if results[command.id] == nil {
            logRuns.append(command.id)
            results[command.id] = Data("done \(command.type)".utf8)
        }
        if !losesAnswers { emit(.answer(commandID: command.id, body: results[command.id] ?? Data())) }
    }

    private func follow(_ topic: String, after id: Int?) {
        followed.insert(topic)
        let log = logs[topic] ?? []
        if let id, id >= oldestID[topic] ?? 0 {
            for index in log.indices where index > id {
                emit(.event(topic: topic, id: String(index), body: Data(log[index].utf8)))
            }
        } else {
            let last = log.isEmpty ? nil : String(log.count - 1)
            emit(.snapshot(topic: topic, lastEventID: last, body: Data(log.joined(separator: ",").utf8)))
        }
    }

    private func emit(_ message: RelayMessage) {
        let body = Data("frame \(frames.count)".utf8)
        messages[body] = (session, message)
        let frame = RelayFrame(id: String(frames.count), body: body)
        frames.append(frame)
        stream?.yield(frame)
    }

    /// The computer sends the answer to a command that ran before.
    func answer(_ command: RelayCommand) {
        lock.withLock { emit(.answer(commandID: command.id, body: results[command.id] ?? Data())) }
    }

    /// The computer writes one event.
    func write(_ text: String, topic: String = "chats") {
        lock.withLock {
            logs[topic, default: []].append(text)
            guard followed.contains(topic) else { return }
            emit(.event(topic: topic, id: String(logs[topic]!.count - 1), body: Data(text.utf8)))
        }
    }

    /// Sends a frame that no session can open.
    func writeBadFrame() {
        lock.withLock {
            let frame = RelayFrame(id: String(frames.count), body: Data("bad \(frames.count)".utf8))
            frames.append(frame)
            stream?.yield(frame)
        }
    }

    func dropStream(_ error: any Error = URLError(.networkConnectionLost)) {
        lock.withLock {
            stream?.finish(throwing: error)
            stream = nil
        }
    }

    /// The server loses one frame and forgets the older ones, as after 10 minutes.
    func expireFrames() {
        lock.withLock {
            frames.append(RelayFrame(id: nil, body: Data()))
            firstFrame = frames.count
        }
    }

    /// The computer forgets the events of a topic.
    func expireLog(_ topic: String = "chats") {
        lock.withLock { oldestID[topic] = logs[topic]?.count ?? 0 }
    }

    /// The computer starts again and knows no session.
    func restartComputer() {
        lock.withLock {
            followed = []
            session = -1
            emit(.otherSession)
        }
    }

    // MARK: Session

    func makeSession() -> any RemoteSession {
        lock.withLock {
            nextSession += 1
            return FakeSession(relay: self, number: nextSession)
        }
    }

    final class FakeSession: RemoteSession, @unchecked Sendable {
        let relay: FakeRelay
        let number: Int
        private var counter = 0

        init(relay: FakeRelay, number: Int) {
            self.relay = relay
            self.number = number
        }

        func start() throws -> Data {
            if let error = relay.startError { throw error }
            return Data("hello \(number)".utf8)
        }

        func seal(_ command: RelayCommand) throws -> Data {
            counter += 1
            let body = Data("sealed \(number) \(counter)".utf8)
            relay.lock.withLock { relay.sealed[body] = (number, command) }
            return body
        }

        func open(_ body: Data) throws -> RelayMessage {
            guard let (session, message) = relay.lock.withLock({ relay.messages[body] }) else {
                throw RelayFailure.badEvent
            }
            if session == -1 { throw RelayFailure.sessionEnded }
            return session == number ? message : .otherSession
        }

        func end() { relay.lock.withLock { relay.logEndedSessions.append(number) } }
    }
}
