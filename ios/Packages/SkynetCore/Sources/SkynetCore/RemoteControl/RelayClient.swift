import Foundation

public enum RelayState: Equatable, Sendable {
    case connecting
    case connected
    /// The client tries again by itself.
    case waiting(RelayFailure)
    /// The client stopped. The person must act first.
    case stopped(RelayFailure)
}

/// What a follower of a topic gets.
public enum RelayUpdate: Equatable, Sendable {
    /// Replaces all content. Events after `lastEventID` follow.
    case snapshot(Data, lastEventID: String? = nil)
    case event(id: String?, body: Data)
}

/// The connection to one computer.
///
/// It keeps the event stream open, renews the session, and continues each followed topic with
/// no lost and no repeated event. It never sends a command again by itself: after a lost answer,
/// ask with `RemoteCommand.status(of:)`.
public actor RelayClient {
    /// Makes the command that follows a topic from an event id. With no id, it asks for a snapshot.
    public typealias FollowCommand = @Sendable (_ lastEventID: String?) throws -> RemoteCommand
    public typealias Updates = AsyncThrowingStream<RelayUpdate, any Error>

    private struct Topic {
        let token = UUID()
        let command: FollowCommand
        let updates: Updates.Continuation
        var lastEventID: String?
        var recentIDs = RecentIDs()
        /// True when the follow command went out in this session.
        var isFollowed = false
        /// False until the first snapshot. Events of an earlier follower can come before it.
        var hasSnapshot = false
    }

    private struct Pending {
        /// The same command id can wait again after its first wait ended.
        let token = UUID()
        var waiters: [CheckedContinuation<Data, any Error>]
        let timeout: Task<Void, Never>
        var isPosted = false
    }

    static let maxLifetime = Duration.seconds(RemoteSession.maxSeconds)
    static let startTimeout = Duration.seconds(15)
    /// A connection that lives this long is good, and the delay starts again from the shortest.
    static let stableTime = Duration.seconds(60)
    /// Encryption and headers make a command larger. The server limit for a batch is 256 KB.
    static let maxBatchBytes = 160 * 1024

    private let route: any RemoteRoute
    private let makeSession: @Sendable () throws -> any RelaySession
    private let clock: any Clock<Duration>
    private var backoff: RelayBackoff

    private var runner: Task<Void, Never>?
    private var reader: Task<Void, any Error>?
    private var delay: Task<Void, any Error>?
    /// True when `start` ran after the connection was lost, but before the delay began.
    private var skipsDelay = false
    private var session: (any RelaySession)?
    /// True when the computer accepted the session.
    private var isReady = false
    private var sessionTimer: Task<Void, Never>?
    private var stableTimer: Task<Void, Never>?
    private var cursor: String?
    private var recentFrames = RecentIDs()
    /// The reason when the client itself closes the stream.
    private var dropReason: RelayFailure?

    private var state = RelayState.connecting
    private var stateFollowers: [UUID: AsyncStream<RelayState>.Continuation] = [:]
    private var limits: RemoteLimits?
    private var limitFollowers: [UUID: AsyncStream<RemoteLimits>.Continuation] = [:]
    private var topics: [String: Topic] = [:]
    private var pending: [String: Pending] = [:]
    private var outbox: [RemoteCommand] = []
    private var isPosting = false
    /// Goes up at each new session. A late result of an older one must not touch the present one.
    private var epoch = 0
    /// Goes up each time the server says that the computer is offline. The commands of that time are lost,
    /// but the session and the stream stay good.
    private var offlineCount = 0

    public init(
        route: any RemoteRoute,
        clock: any Clock<Duration> = ContinuousClock(),
        random: @escaping @Sendable () -> Double = { .random(in: 0..<1) },
        makeSession: @escaping @Sendable () throws -> any RelaySession
    ) {
        self.route = route
        self.clock = clock
        self.backoff = RelayBackoff(random: random)
        self.makeSession = makeSession
    }

    // MARK: Connection

    /// Connects, or tries again at once and resets the delay.
    ///
    /// - Parameter isNewNetwork: The open stream can be dead with no error, for example after a network
    ///   change or a time in the background. The client opens a new one from the last event id.
    public func start(isNewNetwork: Bool = false) {
        backoff.reset()
        if runner == nil {
            set(.connecting)
            runner = Task { await run() }
        } else {
            skipsDelay = true
            delay?.cancel()
            if isNewNetwork { reader?.cancel() }
        }
    }

    /// Closes the connection and deletes the session keys. Followers end.
    public func stop() {
        runner?.cancel()
        runner = nil
        reader?.cancel()
        delay?.cancel()
        skipsDelay = false
        stableTimer?.cancel()
        endSession()
        for topic in topics.values { topic.updates.finish() }
        topics = [:]
        for follower in stateFollowers.values { follower.finish() }
        stateFollowers = [:]
        for follower in limitFollowers.values { follower.finish() }
        limitFollowers = [:]
        limits = nil
        state = .connecting
    }

    /// Waits after `stop` until the last connection does no more work.
    func connectionEnd() async { _ = await reader?.result }

    /// Gives the present state and each change.
    public func states() -> AsyncStream<RelayState> {
        let (stream, continuation) = AsyncStream.makeStream(of: RelayState.self)
        let id = UUID()
        stateFollowers[id] = continuation
        continuation.onTermination = { [weak self] _ in
            Task { await self?.removeStateFollower(id) }
        }
        continuation.yield(state)
        return stream
    }

    private func removeStateFollower(_ id: UUID) {
        stateFollowers[id] = nil
    }

    /// What the computer allows: the newest value, then each change.
    public func limitUpdates() -> AsyncStream<RemoteLimits> {
        let (stream, continuation) = AsyncStream.makeStream(of: RemoteLimits.self)
        let id = UUID()
        limitFollowers[id] = continuation
        continuation.onTermination = { [weak self] _ in
            Task { await self?.removeLimitFollower(id) }
        }
        if let limits { continuation.yield(limits) }
        return stream
    }

    private func removeLimitFollower(_ id: UUID) {
        limitFollowers[id] = nil
    }

    private func set(_ new: RelayState) {
        guard new != state else { return }
        state = new
        for follower in stateFollowers.values { follower.yield(new) }
    }

    private func run() async {
        while !Task.isCancelled {
            dropReason = nil
            var failure = RelayFailure.unreachable
            let connection = Task { try await connect() }
            reader = connection
            do {
                try await connection.value
            } catch {
                failure = RelayFailure(error)
            }
            if Task.isCancelled { return }
            stableTimer?.cancel()
            failure = dropReason ?? failure
            if !isReady { endSession() }

            // The person must act on these, so a new try cannot help.
            if failure.isFinal || failure == .noConsent {
                runner = nil
                endSession()
                set(.stopped(failure))
                for topic in topics.values { topic.updates.finish(throwing: failure) }
                topics = [:]
                return
            }
            switch failure {
            case .eventExpired:
                // The followed topics continue from their own ids in a new session.
                cursor = nil
                endSession()
            case .badEvent, .sessionEnded:
                endSession()
            default:
                break
            }
            set(
                skipsDelay || failure == .sessionEnded || failure == .eventExpired
                    ? .connecting : .waiting(failure))
            let pause = backoff.next()
            let sleeper = Task { [clock] in try await clock.sleep(for: pause) }
            delay = sleeper
            if skipsDelay { sleeper.cancel() }
            _ = try? await sleeper.value
            if Task.isCancelled { return }
            skipsDelay = false
            set(.connecting)
        }
    }

    /// Opens the stream and reads it to its end.
    private func connect() async throws {
        // Only a stream with no id makes the computer start a session.
        if session == nil { cursor = nil }
        let frames = try await route.events(after: cursor)
        try Task.checkCancellation()
        if session == nil { session = try makeSession() }
        for try await frame in frames {
            try Task.checkCancellation()
            switch frame {
            case .computerOnline(true) where isReady:
                connected()
            case .computerOnline(true):
                set(.connecting)
                expireSession(after: Self.startTimeout, reason: .offline)
            case .computerOnline(false):
                // The stream stays open, so the phone sees at once when the computer comes back.
                if !isReady { sessionTimer?.cancel() }
                offlineCount += 1
                losePending()
                set(.waiting(.offline))
            case .message(let id, let body):
                try await receive(body, id: id)
            }
        }
    }

    private func receive(_ body: Data, id: String?) async throws {
        if let id, recentFrames.contains(id) { return }
        guard let session else { throw RelayFailure.sessionEnded }
        if let id {
            recentFrames.insert(id)
            cursor = id
        }
        let messages: [RelayMessage]
        do {
            messages = try await session.open(body)
        } catch {
            // The stream continues after this frame, so only a new session can fill the gap.
            if self.session === session { endSession() }
            throw error
        }
        for message in messages {
            guard self.session === session else { throw RelayFailure.sessionEnded }
            try await handle(message)
        }
    }

    private func handle(_ message: RelayMessage) async throws {
        switch message {
        case .hello(let answer):
            // It can come in an open session: the computer started again.
            resetSession()
            set(.connecting)
            // A computer that does not go on is offline.
            expireSession(after: Self.startTimeout, reason: .offline)
            try await route.post([answer])
        case .ready:
            expireSession(after: Self.maxLifetime, reason: .sessionEnded)
            connected()
        case .limits(let limits):
            self.limits = limits
            for follower in limitFollowers.values { follower.yield(limits) }
        case .answer(let id, let body):
            finish(id, with: .success(body))
        case .refusal(let id, let failure):
            finish(id, with: .failure(failure))
        case .snapshot(let name, let lastEventID, let body):
            guard var topic = topics[name] else { return }
            topic.hasSnapshot = true
            topic.lastEventID = lastEventID
            topic.recentIDs = RecentIDs()
            if let lastEventID { topic.recentIDs.insert(lastEventID) }
            topics[name] = topic
            topic.updates.yield(.snapshot(body, lastEventID: lastEventID))
        case .event(let name, let id, let body):
            guard var topic = topics[name], topic.hasSnapshot else { return }
            if let id {
                guard !topic.recentIDs.contains(id) else { return }
                topic.lastEventID = id
                topic.recentIDs.insert(id)
                topics[name] = topic
            }
            topic.updates.yield(.event(id: id, body: body))
        }
    }

    private func connected() {
        isReady = true
        skipsDelay = false
        stableTimer?.cancel()
        stableTimer = Task { [clock] in
            guard (try? await clock.sleep(for: Self.stableTime)) != nil, !Task.isCancelled else { return }
            backoff.reset()
        }
        set(.connected)
        for name in topics.keys { sendFollow(name) }
    }

    /// Closes the stream for a reason that the client found itself.
    private func drop(_ reason: RelayFailure) {
        dropReason = reason
        reader?.cancel()
    }

    private func expireSession(after lifetime: Duration, reason: RelayFailure) {
        sessionTimer?.cancel()
        sessionTimer = Task { [clock] in
            guard (try? await clock.sleep(for: lifetime)) != nil, !Task.isCancelled else { return }
            endSession()
            drop(reason)
        }
    }

    private func endSession() {
        session?.end()
        session = nil
        sessionTimer?.cancel()
        resetSession()
    }

    private func resetSession() {
        epoch += 1
        isReady = false
        for name in topics.keys { topics[name]?.isFollowed = false }
        // A post of this session can still run. The next session must not wait for it.
        isPosting = false
        losePending()
    }

    private func losePending() {
        outbox = []
        for id in pending.keys { finish(id, with: .failure(.answerLost)) }
    }

    // MARK: Topics

    /// Follows a topic: first a snapshot, then each event one time. A second follower of the
    /// same topic replaces the first one. The stream throws when the computer refuses.
    public func follow(_ name: String, command: @escaping FollowCommand) -> Updates {
        follow(name, after: nil, command: command)
    }

    /// Continues a topic that another client followed until `lastEventID`. With no id, a
    /// snapshot comes first.
    func follow(_ name: String, after lastEventID: String?, command: @escaping FollowCommand) -> Updates {
        let (stream, continuation) = Updates.makeStream()
        if case .stopped(let failure) = state {
            continuation.finish(throwing: failure)
            return stream
        }
        topics[name]?.updates.finish()
        var topic = Topic(command: command, updates: continuation)
        if let lastEventID {
            topic.lastEventID = lastEventID
            topic.recentIDs.insert(lastEventID)
            topic.hasSnapshot = true
        }
        topics[name] = topic
        continuation.onTermination = { [weak self, token = topic.token] _ in
            Task { await self?.removeTopic(name, token: token) }
        }
        sendFollow(name)
        return stream
    }

    private func removeTopic(_ name: String, token: UUID) {
        if topics[name]?.token == token { topics[name] = nil }
    }

    private func sendFollow(_ name: String) {
        guard isReady, state == .connected, let topic = topics[name], !topic.isFollowed else { return }
        topics[name]?.isFollowed = true
        let current = epoch
        let offlineBefore = offlineCount
        Task {
            do {
                _ = try await send(topic.command(topic.lastEventID))
            } catch {
                guard topics[name]?.token == topic.token, epoch == current else { return }
                switch RelayFailure(error) {
                case let refusal where refusal.isRefusal:
                    topics.removeValue(forKey: name)?.updates.finish(throwing: refusal)
                case let failure:
                    topics[name]?.isFollowed = false
                    guard offlineCount == offlineBefore else {
                        // `connected` follows the topic again. If it already ran, this call does it.
                        sendFollow(name)
                        return
                    }
                    drop(failure == .answerLost ? .sessionEnded : failure)
                }
            }
        }
    }

    // MARK: Commands

    /// Sends a command and returns the answer.
    ///
    /// After `.answerLost` the computer may have done the work: ask with `RemoteCommand.status(of:)`.
    /// Nothing waits for a computer that is not connected.
    public func send(_ command: RemoteCommand, timeout: Duration = .seconds(60)) async throws -> Data {
        switch state {
        case .connected where isReady: break
        case .waiting(let failure), .stopped(let failure): throw failure
        default: throw RelayFailure.unreachable
        }
        return try await withCheckedThrowingContinuation { waiter in
            if pending[command.id] != nil {
                pending[command.id]?.waiters.append(waiter)
                return
            }
            let timer = Task { [clock] in
                guard (try? await clock.sleep(for: timeout)) != nil, !Task.isCancelled else { return }
                finish(command.id, with: .failure(.answerLost))
            }
            pending[command.id] = Pending(waiters: [waiter], timeout: timer)
            outbox.append(command)
            if !isPosting, let session {
                isPosting = true
                Task { [epoch] in await postAll(session, epoch: epoch) }
            }
        }
    }

    private func finish(_ id: String, with result: Result<Data, RelayFailure>) {
        guard let command = pending.removeValue(forKey: id) else { return }
        command.timeout.cancel()
        let result = result == .failure(.answerLost) && !command.isPosted
            ? .failure(.unreachable) : result
        for waiter in command.waiters { waiter.resume(with: result) }
    }

    private struct Sealed {
        let id: String
        let token: UUID
        let body: Data
    }

    private func isWaiting(_ id: String, _ token: UUID) -> Bool { pending[id]?.token == token }

    /// Sends one batch at a time, because the computer refuses a counter that goes back.
    private func postAll(_ session: any RelaySession, epoch: Int) async {
        defer { if self.epoch == epoch { isPosting = false } }
        while self.epoch == epoch, !outbox.isEmpty {
            var batch: [Sealed] = []
            var bytes = 0
            while let next = outbox.first, batch.isEmpty || bytes + next.body.count <= Self.maxBatchBytes {
                outbox.removeFirst()
                guard let token = pending[next.id]?.token else { continue }
                do {
                    let body = try await session.seal(next)
                    guard self.epoch == epoch else { return }
                    batch.append(Sealed(id: next.id, token: token, body: body))
                    bytes += next.body.count
                } catch {
                    guard self.epoch == epoch else { return }
                    let failure = RelayFailure(error)
                    // The command did not leave the phone, and only a new session can send again.
                    if isWaiting(next.id, token) {
                        finish(next.id, with: .failure(failure == .sessionEnded ? .unreachable : failure))
                    }
                    if failure == .sessionEnded { drop(failure) }
                }
            }
            if !batch.isEmpty { await post(batch, epoch: epoch) }
        }
    }

    private func post(_ sealed: [Sealed], epoch: Int) async {
        // Face ID can take longer than the time limit. The person already read that such a command was not sent.
        // The computer accepts the gap in the counters.
        let batch = sealed.filter { isWaiting($0.id, $0.token) }
        guard !batch.isEmpty else { return }
        for item in batch { pending[item.id]?.isPosted = true }
        let offlineBefore = offlineCount
        do {
            try await route.post(batch.map(\.body))
        } catch {
            // The end of the session already ended these commands. The same ids can wait again now.
            guard self.epoch == epoch else { return }
            let failure = error as? RelayFailure
            if failure == .noConsent, batch.count > 1 {
                // A stop must not fail because a text in the same batch needs consent.
                for item in batch where self.epoch == epoch { await post([item], epoch: epoch) }
                return
            }
            for item in batch where isWaiting(item.id, item.token) {
                finish(item.id, with: .failure(failure ?? .answerLost))
            }
            // The open stream can say it first.
            let isKnown = failure == .offline && offlineCount != offlineBefore
            if let failure, failure.isFinal || failure == .offline, !isKnown { drop(failure) }
        }
    }
}
