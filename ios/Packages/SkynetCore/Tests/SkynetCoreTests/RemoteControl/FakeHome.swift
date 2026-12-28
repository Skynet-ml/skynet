import Foundation

@testable import SkynetCore

/// One computer with a server route and direct addresses. Each connection has its own session.
/// The event logs and the results of the commands are the same on all routes.
final class FakeHome: @unchecked Sendable {
    enum Answer { case works, silent, wrongKey, accessRefused, noKeyCheck }

    /// One open connection.
    final class Channel {
        let name: String
        let send: (RelayFrame) -> Void
        let end: ((any Error)?) -> Void
        var session: Int?
        var counter = 0
        var followed: Set<String> = []

        init(name: String, send: @escaping (RelayFrame) -> Void, end: @escaping ((any Error)?) -> Void) {
            self.name = name
            self.send = send
            self.end = end
        }
    }

    static let keyHash = Data(repeating: 7, count: 32)
    private static let hello = Data("computer hello".utf8)

    /// A command with a readable name. It needs no server.
    static func command(_ name: String, _ type: RemoteCommandType = .gitStatus) -> RemoteCommand {
        try! RemoteCommand(type, chatID: "", turnID: "", callID: "", body: Data("{}".utf8), idBytes: Data(name.utf8))
    }

    private static func name(_ command: RemoteCommand) -> String { String(decoding: command.idBytes, as: UTF8.self) }

    let lock = NSRecursiveLock()
    private var channels: [String: Channel] = [:]
    /// The last channel of the server route. Its session goes on when only the stream of the
    /// phone ends, and the server keeps the messages.
    private var server: Channel?
    private var serverFrames: [RelayFrame] = []
    private var messages: [Data: (session: Int, message: RelayMessage)] = [:]
    private var sealed: [Data: (session: Int, counter: Int, command: RemoteCommand)] = [:]
    private var nextSession = 0
    private var nextMessage = 0
    private var logs: [String: [String]] = [:]
    private var results: [String: Data] = [:]

    /// How each address answers. The server route has the name "server".
    private var answers: [String: Answer] = [:]
    private var _runs: [String] = []
    private var _arrivals: [String] = []
    private var _notes: [String] = []
    private var _faults: [String] = []
    private var _refusal: (String, RemoteCommand) -> RelayFailure? = { _, _ in nil }
    private var _losesAnswers: Set<String> = []
    private var _serverFailure: RelayFailure?
    private var _access: Result<DirectAccess, RelayFailure> = .failure(.refused(code: "failed", reason: "no_address"))
    private var _accessQuestions = 0
    private var _holdsAccess = false
    private var heldAccess: [() -> Void] = []
    private var _holdsNextProof = false
    private var heldProof: CheckedContinuation<Void, Never>?

    /// The ids of the commands that did work.
    var runs: [String] { lock.withLock { _runs } }
    /// Each command that arrived, as "route id".
    var arrivals: [String] { lock.withLock { _arrivals } }
    /// The opens and closes of all routes, in order.
    var notes: [String] { lock.withLock { _notes } }
    /// Wrong sessions and counters.
    var faults: [String] { lock.withLock { _faults } }
    var refusal: (String, RemoteCommand) -> RelayFailure? {
        get { lock.withLock { _refusal } }
        set { lock.withLock { _refusal = newValue } }
    }
    /// The routes that run a command but never answer it.
    var losesAnswers: Set<String> {
        get { lock.withLock { _losesAnswers } }
        set { lock.withLock { _losesAnswers = newValue } }
    }
    var serverFailure: RelayFailure? {
        get { lock.withLock { _serverFailure } }
        set { lock.withLock { _serverFailure = newValue } }
    }
    /// The answer to `route.addresses`.
    var access: Result<DirectAccess, RelayFailure> {
        get { lock.withLock { _access } }
        set { lock.withLock { _access = newValue } }
    }
    /// How many times a phone asked for the addresses.
    var accessQuestions: Int { lock.withLock { _accessQuestions } }
    /// Keeps the answers to `route.addresses` back. Each keeps the value of the time of its question.
    var holdsAccess: Bool {
        get { lock.withLock { _holdsAccess } }
        set { lock.withLock { _holdsAccess = newValue } }
    }
    var heldAccessCount: Int { lock.withLock { heldAccess.count } }
    func releaseAccess() {
        lock.withLock {
            heldAccess.forEach { $0() }
            heldAccess = []
        }
    }
    /// Keeps the next proof of a phone on its way to a direct address. The close of the socket does
    /// not end the wait.
    func holdNextProof() { lock.withLock { _holdsNextProof = true } }
    var isHoldingProof: Bool { lock.withLock { heldProof != nil } }
    func releaseProof() {
        lock.withLock {
            defer { heldProof = nil }
            return heldProof
        }?.resume()
    }
    fileprivate func passProof() async {
        await withCheckedContinuation { continuation in
            let isHeld = lock.withLock {
                guard _holdsNextProof else { return false }
                _holdsNextProof = false
                heldProof = continuation
                return true
            }
            if !isHeld { continuation.resume() }
        }
    }
    var openRoutes: Set<String> { lock.withLock { Set(channels.keys) } }

    func set(_ name: String, _ answer: Answer) { lock.withLock { answers[name] = answer } }
    func answer(_ name: String) -> Answer { lock.withLock { answers[name] ?? .works } }
    func count(_ note: String) -> Int { notes.filter { $0 == note }.count }
    func note(_ text: String) { lock.withLock { _notes.append(text) } }

    // MARK: Connections

    func open(_ channel: Channel) {
        lock.withLock {
            // The computer replaces the session of the same route.
            channels[channel.name]?.end(nil)
            channels[channel.name] = channel
            note("open \(channel.name)")
            // A direct connection always starts a new session.
            if channel !== server { channel.send(.message(id: nil, body: Self.hello)) }
        }
    }

    /// A cancelled task holds a lock of the Swift runtime while it calls this. So the work runs
    /// later, or it could wait for a thread that waits for that lock.
    func closed(_ channel: Channel) {
        let name = channel.name
        let id = ObjectIdentifier(channel)
        Task {
            lock.withLock {
                guard let channel = channels[name], ObjectIdentifier(channel) == id else { return }
                channels[name] = nil
                note("close \(name)")
            }
        }
    }

    /// The phone opens the stream of the server route, and reads on after a frame.
    func openServer(_ channel: Channel, after lastID: String?) {
        lock.withLock {
            if let server {
                (channel.session, channel.counter, channel.followed) = (server.session, server.counter, server.followed)
            }
            server = channel
            open(channel)
            channel.send(.computerOnline(true))
            if let last = lastID.flatMap(Int.init) {
                serverFrames.dropFirst(last + 1).forEach(channel.send)
            } else {
                sendToServer(Self.hello)
            }
        }
    }

    /// The network drops a route.
    func drop(_ name: String) {
        let channel = lock.withLock { channels[name] }
        channel?.end(URLError(.networkConnectionLost))
    }

    /// The server tells the phone that the computer has no connection.
    func computerGoesOffline() {
        lock.withLock { server?.send(.computerOnline(false)) }
    }

    /// A post to the server needs no open stream, so it names no channel.
    func receive(_ body: Data, on direct: Channel? = nil) {
        lock.withLock {
            guard let channel = direct ?? server, direct == nil || channels[channel.name] === direct else { return }
            let name = channel.name
            if let text = String(data: body, encoding: .utf8), text.hasPrefix("hello ") {
                channel.session = Int(text.dropFirst(6))!
                channel.counter = 0
                channel.followed = []
                if answer(name) != .silent { emit(.ready, to: channel) }
                return
            }
            guard let item = sealed[body] else { return _faults.append("not sealed") }
            // A post of a closed session can arrive late. The computer does not run it.
            if let session = channel.session, item.session < session { return }
            if item.session != channel.session { return _faults.append("session \(item.session) on \(name)") }
            if item.counter != channel.counter + 1 { _faults.append("counter on \(name)") }
            channel.counter = item.counter
            run(item.command, on: channel)
        }
    }

    private func run(_ command: RemoteCommand, on channel: Channel) {
        if let failure = _refusal(channel.name, command) {
            return emit(.refusal(commandID: command.id, failure: failure), to: channel)
        }
        if command.type == .routeAddresses {
            _accessQuestions += 1
            let message: RelayMessage = switch _access {
            case .success(let access): .answer(commandID: command.id, body: Self.body(of: access))
            case .failure(let failure): .refusal(commandID: command.id, failure: failure)
            }
            if _holdsAccess {
                heldAccess.append { [self] in emit(message, to: channel) }
            } else {
                emit(message, to: channel)
            }
            return
        }
        let isFollow = command.type == .chatsFollowList
        if isFollow {
            let body = try! JSONDecoder().decode([String: String].self, from: command.body)
            note("follow \(channel.name) \(body["after"] ?? "")")
            follow(body["topic"]!, after: body["after"].flatMap(Int.init), on: channel)
        } else {
            let name = Self.name(command)
            _arrivals.append("\(channel.name) \(name)")
            if results[command.id] == nil {
                _runs.append(name)
                results[command.id] = Data("result \(_runs.count)".utf8)
            }
        }
        if !_losesAnswers.contains(channel.name) || isFollow {
            emit(.answer(commandID: command.id, body: results[command.id] ?? Data()), to: channel)
        }
    }

    private static func body(of access: DirectAccess) -> Data {
        let addresses: [[String: Any]] = access.addresses.map { ["host": $0.host, "port": Int($0.port)] }
        return try! JSONSerialization.data(withJSONObject: [
            "addresses": addresses, "certificate_pin": access.keyHash.base64URL,
        ])
    }

    private func follow(_ topic: String, after id: Int?, on channel: Channel) {
        channel.followed.insert(topic)
        let log = logs[topic] ?? []
        if let id {
            for index in log.indices where index > id { emit(event(topic, index), to: channel) }
        } else {
            let last = log.isEmpty ? nil : String(log.count - 1)
            emit(.snapshot(topic: topic, lastEventID: last, body: Data(log.joined(separator: ",").utf8)), to: channel)
        }
    }

    private func event(_ topic: String, _ index: Int) -> RelayMessage {
        .event(topic: topic, id: String(index), body: Data(logs[topic]![index].utf8))
    }

    /// Sends what the computer allows over one route.
    func send(_ limits: RemoteLimits, over name: String) {
        lock.withLock {
            if let channel = channels[name] { emit(.limits(limits), to: channel) }
        }
    }

    private func emit(_ message: RelayMessage, to channel: Channel) {
        nextMessage += 1
        let body = Data("message \(nextMessage)".utf8)
        messages[body] = (channel.session ?? -1, message)
        guard channel === server else { return channel.send(.message(id: nil, body: body)) }
        sendToServer(body)
    }

    private func sendToServer(_ body: Data) {
        serverFrames.append(.message(id: String(serverFrames.count), body: body))
        if let server, channels["server"] === server { server.send(serverFrames.last!) }
    }

    /// The computer writes one event to all open routes.
    func write(_ text: String, topic: String = "chat") {
        lock.withLock {
            logs[topic, default: []].append(text)
            let targets = channels.values.filter { $0 !== server } + [server].compactMap { $0 }
            for channel in targets where channel.followed.contains(topic) {
                emit(event(topic, logs[topic]!.count - 1), to: channel)
            }
        }
    }

    // MARK: Session

    func makeSession() -> any RelaySession {
        lock.withLock {
            nextSession += 1
            return Session(home: self, number: nextSession)
        }
    }

    final class Session: RelaySession, @unchecked Sendable {
        let home: FakeHome
        let number: Int
        private var counter = 0

        init(home: FakeHome, number: Int) {
            self.home = home
            self.number = number
        }

        func seal(_ command: RemoteCommand) async throws -> Data {
            home.lock.withLock {
                counter += 1
                let body = Data("sealed \(number) \(counter)".utf8)
                home.sealed[body] = (number, counter, command)
                return body
            }
        }

        func open(_ body: Data) async throws -> [RelayMessage] {
            if body == FakeHome.hello { return [.hello(answer: Data("hello \(number)".utf8))] }
            guard let (session, message) = home.lock.withLock({ home.messages[body] }) else {
                throw RelayFailure.badEvent
            }
            return session == number ? [message] : []
        }

        func end() {}
    }
}

/// The server route of the computer.
final class FakeServerRoute: RemoteRoute, Sendable {
    let home: FakeHome

    init(home: FakeHome) { self.home = home }

    func events(after lastEventID: String?) async throws -> AsyncThrowingStream<RelayFrame, any Error> {
        home.note("try server")
        if let failure = home.serverFailure { throw failure }
        let (stream, continuation) = AsyncThrowingStream<RelayFrame, any Error>.makeStream()
        let channel = FakeHome.Channel(
            name: "server", send: { continuation.yield($0) },
            end: { continuation.finish(throwing: $0) })
        let box = Box(channel)
        continuation.onTermination = { [home] _ in home.closed(box.channel) }
        home.openServer(channel, after: lastEventID)
        return stream
    }

    func post(_ batch: [Data]) async throws {
        if let failure = home.serverFailure { throw failure }
        for body in batch { home.receive(body) }
    }

    private struct Box: @unchecked Sendable {
        let channel: FakeHome.Channel
        init(_ channel: FakeHome.Channel) { self.channel = channel }
    }
}

/// A TLS WebSocket to one address of the computer.
final class FakeSocket: DirectSocket, @unchecked Sendable {
    static let challenge = Data(repeating: 9, count: 32)

    private let home: FakeHome
    private let name: String
    private let lock = NSLock()
    private let incoming = AsyncThrowingStream<Data, any Error>.makeStream()
    private var channel: FakeHome.Channel?
    private var _sent: [Data] = []
    private var _isClosed = false
    private var _answersPing = true
    private var _pings = 0
    private var stuck: [CheckedContinuation<Void, any Error>] = []

    init(home: FakeHome, address: ComputerAddress) {
        self.home = home
        name = address.host
    }

    var sent: [Data] { lock.withLock { _sent } }
    var isClosed: Bool { lock.withLock { _isClosed } }
    var pings: Int { lock.withLock { _pings } }
    var answersPing: Bool {
        get { lock.withLock { _answersPing } }
        set { lock.withLock { _answersPing = newValue } }
    }

    func open(accepts: @escaping @Sendable (Data) -> Bool) async throws {
        home.note("try \(name)")
        switch home.answer(name) {
        case .accessRefused: throw RouteProblem.localAccessRefused
        case .silent: try await stay()
        case .wrongKey: guard accepts(Data(repeating: 8, count: 32)) else { throw URLError(.secureConnectionFailed) }
        case .works: guard accepts(FakeHome.keyHash) else { throw URLError(.secureConnectionFailed) }
        case .noKeyCheck: break
        }
        ask(Data(#"{"kind":"direct.challenge","challenge":"\#(Self.challenge.base64URL)"}"#.utf8))
    }

    func ask(_ message: Data) { incoming.continuation.yield(message) }

    func send(_ message: Data) async throws {
        let (isFirst, channel) = try lock.withLock {
            if _isClosed { throw URLError(.networkConnectionLost) }
            _sent.append(message)
            return (_sent.count == 1, self.channel)
        }
        if isFirst {
            let channel = FakeHome.Channel(
                name: name,
                send: { [incoming] in if case .message(_, let body) = $0 { incoming.continuation.yield(body) } },
                end: { [incoming] in incoming.continuation.finish(throwing: $0 ?? URLError(.networkConnectionLost)) })
            lock.withLock { self.channel = channel }
            await home.passProof()
            home.open(channel)
            // The computer sees a close that came before the proof.
            if isClosed { home.closed(channel) }
        } else {
            home.receive(message, on: channel)
        }
    }

    func receive() async throws -> Data {
        for try await message in incoming.stream { return message }
        throw URLError(.networkConnectionLost)
    }

    func ping() async throws {
        let answers = lock.withLock {
            _pings += 1
            return _answersPing
        }
        if !answers { try await stay() }
    }

    func close() {
        let (channel, waiting) = lock.withLock {
            _isClosed = true
            defer { stuck = [] }
            return (self.channel, stuck)
        }
        incoming.continuation.finish(throwing: URLError(.cancelled))
        for item in waiting { item.resume(throwing: URLError(.cancelled)) }
        if let channel { home.closed(channel) }
    }

    /// Waits until the socket closes.
    private func stay() async throws {
        try await withCheckedThrowingContinuation { continuation in
            let isClosed = lock.withLock {
                if !_isClosed { stuck.append(continuation) }
                return _isClosed
            }
            if isClosed { continuation.resume(throwing: URLError(.cancelled)) }
        }
    }
}
