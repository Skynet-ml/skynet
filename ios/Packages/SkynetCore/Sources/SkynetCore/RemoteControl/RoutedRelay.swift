import Foundation

/// The direct addresses of a computer and the hash of its TLS key. The computer sends both over
/// the paired channel, so the first connection needs our server.
public struct DirectAccess: Codable, Equatable, Sendable {
    public let addresses: [ComputerAddress]
    public let keyHash: Data

    public init(addresses: [ComputerAddress], keyHash: Data) {
        self.addresses = addresses
        self.keyHash = keyHash
    }
}

/// What the phone keeps of the routes to one computer. With it, the direct route also works
/// after a new start of the app while our server is down.
public struct RouteRecord: Codable, Equatable, Sendable {
    public var access: DirectAccess?
    /// The last direct address that worked, by network.
    public var lastGood: [String: ComputerAddress] = [:]

    public init() {}
}

/// The state of all routes to one computer, for the screens.
public struct RouteStatus: Equatable, Sendable {
    public var state = RelayState.connecting
    /// The route that carries the messages. Nothing while no route is open.
    public var kind: RouteKind?
    /// Why the last direct try failed. Nothing after a good one.
    public var problem: RouteProblem?
    /// The computer has an address on a local network, so iOS will ask for access.
    public var hasLocalAddress = false

    public init() {}
}

/// Everything that `RoutedRelay` needs for one computer.
public struct RouteSetup: Sendable {
    let server: any RemoteRoute
    let makeDirect: @Sendable (ComputerAddress, _ keyHash: Data) -> DirectRoute
    let makeSession: @Sendable () throws -> any RemoteSession
    let readAccess: @Sendable (any ComputerRelay) async throws -> DirectAccess
    let save: @Sendable (RouteRecord) -> Void

    /// `readAccess` sends the command of the `route` group. It throws `.refused` when the
    /// computer does not allow the direct route.
    public init(
        server: any RemoteRoute,
        makeDirect: @escaping @Sendable (ComputerAddress, _ keyHash: Data) -> DirectRoute,
        makeSession: @escaping @Sendable () throws -> any RemoteSession,
        readAccess: @escaping @Sendable (any ComputerRelay) async throws -> DirectAccess,
        save: @escaping @Sendable (RouteRecord) -> Void
    ) {
        self.server = server
        self.makeDirect = makeDirect
        self.makeSession = makeSession
        self.readAccess = readAccess
        self.save = save
    }
}

/// The connection to one computer over the best route. A chat uses it as it uses `RelayClient`.
///
/// Each route has its own client with its own session, because the computer makes a new session
/// for each connection and a counter belongs to one session. Event ids and command ids are the
/// same on all routes, so only they pass from one route to the next: a topic continues after its
/// last event id, and a command that lost its answer goes out again with the same id.
public actor RoutedRelay: ComputerRelay {
    private final class Link {
        let client: RelayClient
        let target: RouteTarget
        var watcher: Task<Void, Never>?
        var isOpen = false
        var failure: RelayFailure?
        /// The commands that wait for an answer on this link.
        var sends = 0
        /// Runs while an old link waits for its last answers.
        var drain: Task<Void, Never>?
        var isDraining: Bool { drain != nil }

        init(client: RelayClient, target: RouteTarget) {
            self.client = client
            self.target = target
        }
    }

    private struct Topic {
        let token = UUID()
        let command: RelayClient.FollowCommand
        let updates: RelayClient.Updates.Continuation
        var lastEventID: String?
        /// The only link whose events count.
        var linkID: Int?
        var reader: Task<Void, Never>?
    }

    /// The code of the computer when the direct route needs a new list of removed phones.
    public static let serverNeededCode = "server_needed"
    /// An old route gets this time for the answers that it owes. A dead one never sends them.
    static let drainTime = Duration.seconds(5)
    /// A command without an answer waits this long for the next route.
    static let nextRouteTime = Duration.seconds(15)
    private static let maxTries = 3
    /// The question of iOS opens right after the first refused try and makes the app inactive. An
    /// app that is still active after this time has no open question.
    static let questionTime = Duration.seconds(5)

    private let setup: RouteSetup
    private let clock: any Clock<Duration>
    private let random: @Sendable () -> Double
    private var chooser: RouteChooser
    private var record: RouteRecord
    private var isDirectOn: Bool
    private var mayUseLocalNetwork: Bool

    private var isRunning = false
    private var isAppActive = true
    /// The time since the first try without local network access.
    private var sinceRefusal: (@Sendable () -> Duration)?
    /// True when the question of iOS about the local network cannot be open any more.
    private var isQuestionAnswered = false
    private var links: [Int: Link] = [:]
    private var timers: [RouteChooser.Timer: (token: UUID, task: Task<Void, Never>)] = [:]
    private var topics: [String: Topic] = [:]
    private var status = RouteStatus()
    /// The last status that the followers got.
    private var published = RouteStatus()
    private var followers: [UUID: AsyncStream<RouteStatus>.Continuation] = [:]
    /// Counts the times that a route became ready.
    private var openings = 0
    private var waiters: [UUID: CheckedContinuation<Bool, Never>] = [:]

    public init(
        setup: RouteSetup, record: RouteRecord = RouteRecord(), isDirectOn: Bool, mayUseLocalNetwork: Bool,
        clock: any Clock<Duration> = ContinuousClock(),
        random: @escaping @Sendable () -> Double = { .random(in: 0..<1) }
    ) {
        self.setup = setup
        self.record = record
        self.isDirectOn = isDirectOn
        self.mayUseLocalNetwork = mayUseLocalNetwork
        self.clock = clock
        self.random = random
        chooser = RouteChooser(lastGood: record.lastGood, random: random)
        _ = chooser.handle(.addresses(Self.usable(record.access, isDirectOn, mayUseLocalNetwork)))
        status.hasLocalAddress = Self.hasLocalAddress(record.access)
    }

    // MARK: Life

    /// Connects, or tries all routes again at once.
    public func start() {
        if case .stopped = status.state { status.state = .connecting }
        isRunning = true
        feed(.start)
    }

    /// Call it for each change between active and inactive. An active app tries all routes again
    /// at once.
    ///
    /// A question of iOS makes the app inactive, and its answer makes the app active. So "Allow"
    /// leads to a direct try with no delay, and a try that is refused after that is a real refusal.
    public func setAppActive(_ isActive: Bool) {
        guard isActive != isAppActive else { return }
        isAppActive = isActive
        guard isActive else { return }
        if sinceRefusal != nil { isQuestionAnswered = true }
        if isRunning { start() }
    }

    /// Closes the direct route. Topics continue after the next `start` or when the app is active.
    public func enterBackground() { feed(.background) }

    public func networkChanged(to name: String?) { feed(.networkChanged(name)) }

    /// `mayUseLocalNetwork` is false until the person read why iOS will ask.
    public func setOptions(isDirectOn: Bool, mayUseLocalNetwork: Bool) {
        self.isDirectOn = isDirectOn
        self.mayUseLocalNetwork = mayUseLocalNetwork
        if !isDirectOn { status.problem = nil }
        updateAddresses()
    }

    /// Closes all routes and deletes the session keys. Followers end.
    public func stop() {
        end(.success(()))
        for follower in followers.values { follower.finish() }
        followers = [:]
        status.state = .connecting
    }

    /// Gives the present status and each change.
    public func statuses() -> AsyncStream<RouteStatus> {
        let (stream, continuation) = AsyncStream.makeStream(of: RouteStatus.self)
        let id = UUID()
        followers[id] = continuation
        continuation.onTermination = { [weak self] _ in
            Task { await self?.removeFollower(id) }
        }
        continuation.yield(status)
        return stream
    }

    private func removeFollower(_ id: UUID) { followers[id] = nil }

    private func end(_ result: Result<Void, RelayFailure>) {
        isRunning = false
        _ = chooser.handle(.stop)
        for id in links.keys { close(id) }
        for timer in timers.values { timer.task.cancel() }
        timers = [:]
        let ended = topics.values
        topics = [:]
        for topic in ended {
            topic.reader?.cancel()
            if case .failure(let failure) = result {
                topic.updates.finish(throwing: failure)
            } else {
                topic.updates.finish()
            }
        }
        releaseWaiters(false)
        publish()
    }

    // MARK: Routes

    private static func usable(_ access: DirectAccess?, _ isOn: Bool, _ mayUseLocal: Bool) -> [ComputerAddress] {
        // A VPN is not a local network for iOS (Apple TN3179), so it needs no question.
        isOn ? (access?.addresses ?? []).filter { mayUseLocal || $0.kind != .direct } : []
    }

    private static func hasLocalAddress(_ access: DirectAccess?) -> Bool {
        access?.addresses.contains { $0.kind == .direct } ?? false
    }

    private func updateAddresses() {
        status.hasLocalAddress = Self.hasLocalAddress(record.access)
        feed(.addresses(Self.usable(record.access, isDirectOn, mayUseLocalNetwork)))
    }

    /// Runs without a suspension, so an event never sees half of another one.
    private func feed(_ event: RouteChooser.Event) {
        for action in chooser.handle(event) {
            switch action {
            case .open(let link): open(link)
            case .retry(let id): if let client = links[id]?.client { Task { await client.start() } }
            case .use(let id): use(id)
            case .drain(let id): drain(id)
            case .close(let id): close(id)
            case .schedule(let timer, let delay): schedule(timer, after: delay)
            case .cancel(let timer): timers.removeValue(forKey: timer)?.task.cancel()
            }
        }
        if chooser.lastGood != record.lastGood {
            record.lastGood = chooser.lastGood
            setup.save(record)
        }
        publish()
    }

    private func schedule(_ timer: RouteChooser.Timer, after delay: Duration) {
        timers[timer]?.task.cancel()
        let token = UUID()
        let task = Task { [clock] in
            guard (try? await clock.sleep(for: delay)) != nil else { return }
            fire(timer, token)
        }
        timers[timer] = (token, task)
    }

    private func fire(_ timer: RouteChooser.Timer, _ token: UUID) {
        guard timers[timer]?.token == token else { return }
        timers[timer] = nil
        if timer == .attempt, let target = chooser.attempt?.target { report(.noAnswer, of: target) }
        feed(.timer(timer))
    }

    private func open(_ new: RouteChooser.Link) {
        let route: any RemoteRoute
        var direct: DirectRoute?
        switch new.target {
        case .server:
            // The computer has one session for the server route. An old one would only disturb it.
            for (id, link) in links where link.target == .server { close(id) }
            route = setup.server
        case .computer(let address):
            let made = setup.makeDirect(address, record.access?.keyHash ?? Data())
            route = made
            direct = made
        }
        let client = RelayClient(route: route, clock: clock, random: random, makeSession: setup.makeSession)
        let link = Link(client: client, target: new.target)
        links[new.id] = link
        link.watcher = Task { [weak self, direct] in
            let states = await client.states()
            if !Task.isCancelled { await client.start() }
            for await state in states {
                let problem = await direct?.problem
                await self?.changed(new.id, to: state, problem)
            }
        }
    }

    private func changed(_ id: Int, to state: RelayState, _ problem: RouteProblem?) {
        guard let link = links[id] else { return }
        switch state {
        case .connected:
            guard !link.isOpen else { return }
            link.isOpen = true
            link.failure = nil
            if link.target != .server { status.problem = nil }
            if case .computer(let address) = link.target, address.kind == .direct { isQuestionAnswered = true }
            feed(.opened(id))
            if chooser.active?.id == id {
                openings += 1
                releaseWaiters(true)
                readAccess(over: link, id)
            }
        case .connecting:
            link.failure = nil
            // The session ended. A direct connection cannot get a new one.
            if link.isOpen { lost(id, problem) } else { publish() }
        case .waiting(let failure), .stopped(let failure):
            link.failure = failure
            if link.target == .server, case .stopped = state {
                status.state = .stopped(failure)
                end(.failure(failure))
            } else {
                // A device with the same address in another network can fail in each way. So only
                // the server route can say that the pairing is gone.
                lost(id, problem ?? .failure(failure))
            }
        }
    }

    private func lost(_ id: Int, _ problem: RouteProblem?) {
        guard let link = links[id] else { return }
        link.isOpen = false
        if link.target != .server {
            if let problem, !link.isDraining { report(problem, of: link.target) }
            close(id)
        } else if link.isDraining {
            close(id)
        }
        feed(.failed(id))
    }

    /// Keeps the problem of a direct try for the person, when it is sure.
    private func report(_ problem: RouteProblem, of target: RouteTarget) {
        if problem == .localAccessRefused {
            let time = sinceRefusal?()
            if time == nil { sinceRefusal = clock.stopwatch() }
            if let time, time >= Self.questionTime, isAppActive { isQuestionAnswered = true }
            guard isQuestionAnswered else {
                status.problem = nil
                return
            }
        }
        // While a question of the system is open, a failed try says nothing about the computer.
        guard isAppActive else { return }
        // A private network needs no access, so its failure does not hide the missing access.
        if status.problem == .localAccessRefused, case .computer(let address) = target,
            address.kind == .privateNetwork { return }
        status.problem = problem
    }

    private func use(_ id: Int) {
        for name in topics.keys where topics[name]?.linkID != id { read(name, from: id) }
    }

    private func drain(_ id: Int) {
        guard let link = links[id] else { return }
        guard link.sends > 0, link.isOpen else { return close(id) }
        link.drain = Task { [clock] in
            guard (try? await clock.sleep(for: Self.drainTime)) != nil else { return }
            close(id)
        }
    }

    private func close(_ id: Int) {
        guard let link = links.removeValue(forKey: id) else { return }
        link.drain?.cancel()
        link.watcher?.cancel()
        // The start can still run, and a start after the stop would connect again.
        Task { [client = link.client, watcher = link.watcher] in
            await watcher?.value
            await client.stop()
        }
    }

    private func readAccess(over link: Link, _ id: Int) {
        Task { [client = link.client, read = setup.readAccess] in
            let result: DirectAccess?
            do {
                result = try await read(client)
            } catch RelayFailure.refused(let code) where code != Self.serverNeededCode {
                result = nil
            } catch {
                if error as? RelayFailure == .refused(code: Self.serverNeededCode) { serverNeeded(id) }
                return
            }
            // A late answer of an old route must not replace the answer of the present one.
            guard chooser.active?.id == id, result != record.access else { return }
            record.access = result
            setup.save(record)
            updateAddresses()
        }
    }

    private func serverNeeded(_ id: Int) {
        if let link = links[id], link.target != .server { lost(id, .serverNeeded) }
    }

    private func publish() {
        var new = status
        new.kind = nil
        if case .stopped = status.state {
            // Only `start` leaves this state.
        } else if let active = chooser.active {
            new.state = .connected
            switch active.target {
            case .server: new.kind = .server
            case .computer(let address): new.kind = address.kind
            }
        } else if let failure = links.values.first(where: { $0.target == .server })?.failure, !chooser.isSearching {
            new.state = .waiting(failure)
        } else {
            new.state = .connecting
        }
        if case .waiting = new.state { releaseWaiters(false) }
        status = new
        guard new != published else { return }
        published = new
        for follower in followers.values { follower.yield(new) }
    }

    // MARK: Commands

    /// Sends a command over the present route and returns the answer. While the first route or
    /// the next route opens, it waits for a short time.
    ///
    /// When the route closes before the answer, the same command goes out over the next route.
    /// The computer runs one command id only one time over all routes, and gives the first result
    /// again. After `.answerLost` the computer may have done the work.
    public func send(_ command: RelayCommand, timeout: Duration = .seconds(60)) async throws -> Data {
        let elapsed = clock.stopwatch()
        var opening = chooser.active == nil ? openings : openings - 1
        var isPosted = false
        for _ in 1...Self.maxTries {
            guard await nextRoute(after: opening, within: timeout - elapsed()),
                let id = chooser.active?.id, let link = links[id]
            else { break }
            opening = openings
            link.sends += 1
            defer {
                link.sends -= 1
                if link.isDraining, link.sends == 0 { close(id) }
            }
            do {
                return try await link.client.send(command, timeout: timeout - elapsed())
            } catch {
                let failure = RelayFailure(error)
                if failure == .refused(code: Self.serverNeededCode) { serverNeeded(id) }
                // The answer of the computer is always the truth.
                if case .refused = failure { throw failure }
                isPosted = isPosted || failure == .answerLost
                guard failure == .answerLost || failure == .unreachable else {
                    throw isPosted ? .answerLost : failure
                }
            }
        }
        if isPosted { throw RelayFailure.answerLost }
        switch status.state {
        case .waiting(let failure), .stopped(let failure): throw failure
        case .connecting, .connected: throw RelayFailure.unreachable
        }
    }

    /// Returns true when a route is ready that opened after the given opening.
    private func nextRoute(after opening: Int, within time: Duration) async -> Bool {
        guard isRunning, time > .zero else { return false }
        if openings > opening, chooser.active != nil { return true }
        switch status.state {
        case .waiting, .stopped: return false
        case .connecting, .connected: break
        }
        let id = UUID()
        let timer = Task { [clock] in
            guard (try? await clock.sleep(for: min(time, Self.nextRouteTime))) != nil else { return }
            release(id, false)
        }
        defer { timer.cancel() }
        return await withCheckedContinuation { waiters[id] = $0 }
    }

    private func release(_ id: UUID, _ isReady: Bool) {
        waiters.removeValue(forKey: id)?.resume(returning: isReady)
    }

    private func releaseWaiters(_ isReady: Bool) {
        for id in waiters.keys { release(id, isReady) }
    }

    // MARK: Topics

    /// Follows a topic over the present route and each later one. A second follower of the same
    /// topic replaces the first one.
    public func follow(_ name: String, command: @escaping RelayClient.FollowCommand) -> RelayClient.Updates {
        let (stream, continuation) = RelayClient.Updates.makeStream()
        if case .stopped(let failure) = status.state {
            continuation.finish(throwing: failure)
            return stream
        }
        let old = topics[name]
        old?.updates.finish()
        // The reader stays in the topic, so that the new one waits for its end.
        let topic = Topic(command: command, updates: continuation, reader: old?.reader)
        topics[name] = topic
        continuation.onTermination = { [weak self, token = topic.token] _ in
            Task { await self?.removeTopic(name, token) }
        }
        if let active = chooser.active { read(name, from: active.id) }
        return stream
    }

    private func removeTopic(_ name: String, _ token: UUID) {
        guard topics[name]?.token == token else { return }
        topics.removeValue(forKey: name)?.reader?.cancel()
    }

    /// Continues a topic on a link. From now on, events of the old link do not count; the new
    /// link sends them again.
    private func read(_ name: String, from id: Int) {
        guard let topic = topics[name], let client = links[id]?.client else { return }
        topic.reader?.cancel()
        topics[name]?.linkID = id
        topics[name]?.reader = Task { [old = topic.reader, token = topic.token, last = topic.lastEventID] in
            // Two calls of `follow` on one client must arrive in order.
            await old?.value
            guard !Task.isCancelled else { return }
            do {
                for try await update in await client.follow(name, after: last, command: topic.command) {
                    forward(update, name, token, id)
                }
            } catch {
                refused(RelayFailure(error), name, token, id)
            }
        }
    }

    private func forward(_ update: RelayUpdate, _ name: String, _ token: UUID, _ id: Int) {
        guard let topic = topics[name], topic.token == token, topic.linkID == id else { return }
        switch update {
        case .snapshot(_, let last): topics[name]?.lastEventID = last
        case .event(let last, _): topics[name]?.lastEventID = last
        }
        topic.updates.yield(update)
    }

    private func refused(_ failure: RelayFailure, _ name: String, _ token: UUID, _ id: Int) {
        guard let topic = topics[name], topic.token == token, topic.linkID == id, failure.isRefusal else { return }
        if failure == .refused(code: Self.serverNeededCode), links[id]?.target != .server {
            // The topic continues on the server route.
            topics[name]?.linkID = nil
            return serverNeeded(id)
        }
        topics[name] = nil
        topic.updates.finish(throwing: failure)
    }
}

extension Clock where Duration == Swift.Duration {
    /// Returns a function that gives the time since this call.
    fileprivate func stopwatch() -> @Sendable () -> Duration {
        let start = now
        return { start.duration(to: now) }
    }
}
