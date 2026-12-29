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

    private static let maxAddresses = 32

    private struct Answer: Decodable {
        let addresses: [ComputerAddress]
        let certificate_pin: String
    }

    /// Asks the computer. It refuses when no direct route is open.
    static func read(from relay: any ComputerRelay) async throws -> DirectAccess {
        let body = try await relay.send(RemoteCommand(.routeAddresses), timeout: .seconds(60))
        guard let answer = try? JSONDecoder().decode(Answer.self, from: body),
            let hash = try? Data(strictBase64URL: answer.certificate_pin), hash.count == 32,
            answer.addresses.count <= maxAddresses
        else { throw RelayFailure.badEvent }
        return DirectAccess(addresses: answer.addresses, keyHash: hash)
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
    let makeSession: @Sendable () throws -> any RelaySession
    let save: @Sendable (RouteRecord) -> Void

    public init(
        server: any RemoteRoute,
        makeDirect: @escaping @Sendable (ComputerAddress, _ keyHash: Data) -> DirectRoute,
        makeSession: @escaping @Sendable () throws -> any RelaySession,
        save: @escaping @Sendable (RouteRecord) -> Void
    ) {
        self.server = server
        self.makeDirect = makeDirect
        self.makeSession = makeSession
        self.save = save
    }
}

/// The connection to one computer over the best route. A chat uses it as it uses `RelayClient`.
///
/// Each route has its own client with its own session, because the computer makes a new session
/// for each connection and a counter belongs to one session. Event ids and command ids are the
/// same on all routes, so only they pass from one route to the next: a topic continues after its
/// last event id, and a command that did not run goes out again with the same id.
///
/// The commands of `RemoteCommandType.needsServer` always use the server, also while a direct
/// route carries everything else.
public actor RoutedRelay: ComputerRelay {
    private final class Link {
        let client: RelayClient
        let target: RouteTarget
        let direct: DirectRoute?
        var watcher: Task<Void, Never>?
        var limitWatcher: Task<Void, Never>?
        var limits: RemoteLimits?
        var isOpen = false
        /// The number of its last opening, so that a command tries each opening one time.
        var opening = 0
        var failure: RelayFailure?
        /// The client gave up. Only a start makes it try again.
        var isStopped = false
        /// The commands that wait for an answer on this link.
        var sends = 0
        /// Runs while an old link waits for its last answers.
        var drain: Task<Void, Never>?
        var isDraining: Bool { drain != nil }

        init(client: RelayClient, target: RouteTarget, direct: DirectRoute?) {
            self.client = client
            self.target = target
            self.direct = direct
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

    /// The code of the computer for a command that it does not run on a direct route. With no
    /// reason, its list of removed phones is too old, so it runs no command there.
    public static let serverNeededCode = "server_needed"
    /// The reason when only this command needs the server.
    public static let consentReason = "consent"
    /// An old route gets this time for the answers that it owes. A dead one never sends them.
    static let drainTime = Duration.seconds(5)
    /// A command without an answer waits this long for the next route.
    static let nextRouteTime = Duration.seconds(15)
    /// A new direct try waits this long for the end of the old ones. A hung close must leave time in
    /// `RouteChooser.attemptTime` for the new try.
    static let closeTime = Duration.milliseconds(500)
    private static let maxTries = 3
    /// The question of iOS opens right after the first refused try and makes the app inactive. An
    /// app that is still active after this time has no open question.
    static let questionTime = Duration.seconds(5)
    /// After a sleep or a new network, the computer needs some seconds to open its port again. The
    /// phone asks for the addresses again after these times, then not before the next opening.
    static let addressWaits: [Duration] = [.seconds(6), .seconds(18), .seconds(54)]

    private let setup: RouteSetup
    private let clock: any Clock<Duration>
    private let random: @Sendable () -> Double
    private var chooser: RouteChooser
    private var record: RouteRecord
    private var isDirectOn: Bool
    private var mayUseLocalNetwork: Bool

    private var isRunning = false
    private var isAppActive = true
    private var wasInBackground = false
    /// The time since the first try without local network access.
    private var sinceRefusal: (@Sendable () -> Duration)?
    /// True when the question of iOS about the local network cannot be open any more.
    private var isQuestionAnswered = false
    /// Waits until the phone asks for the addresses again.
    private var addressWait: Task<Void, Never>?
    private var links: [Int: Link] = [:]
    /// The direct connections that still close, each for `closeTime` at most. The computer keeps
    /// only the connection that proves its phone last, so an old one must not prove it after a new one.
    private var closings: [Int: Task<Void, Never>] = [:]
    private var timers: [RouteChooser.Timer: (token: UUID, task: Task<Void, Never>)] = [:]
    private var topics: [String: Topic] = [:]
    private var status = RouteStatus()
    /// The last status that the followers got.
    private var published = RouteStatus()
    private var followers: [UUID: AsyncStream<RouteStatus>.Continuation] = [:]
    /// Counts the times that a route became ready.
    private var openings = 0
    /// They wait for any change of the routes.
    private var waiters: [UUID: CheckedContinuation<Void, Never>] = [:]
    private var limitFollowers: [UUID: AsyncStream<RemoteLimits>.Continuation] = [:]
    private var publishedLimits: RemoteLimits?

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

    /// The app is active again, or the person looks at the connection. An open connection can be dead
    /// with no error, so all routes show that they work or start again.
    ///
    /// A question of iOS makes the app inactive, and its answer makes the app active. So "Allow"
    /// leads to a direct try with no delay, and a try that is refused after that is a real refusal.
    public func enterForeground() {
        if !isAppActive, sinceRefusal != nil { isQuestionAnswered = true }
        // After a question for Face ID the open stream is good. Only the background ends a stream.
        let event: RouteChooser.Event = isAppActive ? .foreground : .start
        let keepsStream = !isAppActive && !wasInBackground
        wasInBackground = false
        isAppActive = true
        if case .stopped = status.state { status.state = .connecting }
        isRunning = true
        feed(event)
        // `leaveForeground` stopped the questions for the address, and a stream that stays asks none.
        if keepsStream, let id = chooser.active?.id, let link = links[id], link.isOpen, link.target == .server {
            readAccess(over: link, id)
        }
    }

    /// The app is not active, for example because iOS asks a question. The routes stay open.
    public func leaveForeground() {
        isAppActive = false
        addressWait?.cancel()
    }

    /// Closes the direct route. Topics continue after `enterForeground`.
    public func enterBackground() {
        wasInBackground = true
        feed(.background)
    }

    public func networkChanged(to name: String?) { feed(.networkChanged(name)) }

    /// `mayUseLocalNetwork` is false until the person read why iOS will ask.
    public func setOptions(isDirectOn: Bool, mayUseLocalNetwork: Bool) {
        self.isDirectOn = isDirectOn
        self.mayUseLocalNetwork = mayUseLocalNetwork
        if !isDirectOn { status.problem = nil }
        updateAddresses()
    }

    /// Closes all routes and deletes the session keys. Followers end. It returns when no direct
    /// connection of this relay can reach the computer any more, so the next relay can start.
    public func stop() async {
        end(.success(()))
        for follower in followers.values { follower.finish() }
        followers = [:]
        for follower in limitFollowers.values { follower.finish() }
        limitFollowers = [:]
        publishedLimits = nil
        status.state = .connecting
        for closing in closings.values { await closing.value }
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

    /// The state without the route.
    public func states() -> AsyncStream<RelayState> {
        let statuses = statuses()
        return AsyncStream { continuation in
            let task = Task {
                var last: RelayState?
                for await status in statuses where status.state != last {
                    last = status.state
                    continuation.yield(status.state)
                }
                continuation.finish()
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    /// What the computer allows: the newest value of the present route, then each change.
    public func limitUpdates() -> AsyncStream<RemoteLimits> {
        let (stream, continuation) = AsyncStream.makeStream(of: RemoteLimits.self)
        let id = UUID()
        limitFollowers[id] = continuation
        continuation.onTermination = { [weak self] _ in
            Task { await self?.removeLimitFollower(id) }
        }
        if let publishedLimits { continuation.yield(publishedLimits) }
        return stream
    }

    private func removeLimitFollower(_ id: UUID) { limitFollowers[id] = nil }

    private func changed(_ id: Int, to limits: RemoteLimits) {
        guard let link = links[id] else { return }
        let old = link.limits
        link.limits = limits
        publishLimits()
        // The question at the opening got a refusal. The first limits of a link need no question,
        // because the opening asks.
        guard let old, !Self.allowsRoute(old), Self.allowsRoute(limits), link.isOpen, link.target == .server,
            chooser.active?.id == id
        else { return }
        readAccess(over: link, id)
    }

    private static func allowsRoute(_ limits: RemoteLimits) -> Bool {
        limits.groups.contains { $0.group == "route" && $0.state == "allowed" }
    }

    private func publishLimits() {
        guard let active = chooser.active, let limits = links[active.id]?.limits, limits != publishedLimits
        else { return }
        publishedLimits = limits
        for follower in limitFollowers.values { follower.yield(limits) }
    }

    private func end(_ result: Result<Void, RelayFailure>) {
        isRunning = false
        addressWait?.cancel()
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
        publish()
        releaseWaiters()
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
            case .retry(let id, let isNewNetwork):
                guard let link = links[id] else { continue }
                (link.failure, link.isStopped) = (nil, false)
                Task { [client = link.client] in await client.start(isNewNetwork: isNewNetwork) }
            case .probe(let id):
                if let direct = links[id]?.direct { Task { await direct.probe() } }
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
        if isRunning, chooser.active == nil, !chooser.isSearching, let server = serverLink?.value, server.isStopped,
            let failure = server.failure
        {
            // No route is left, and the server needs an action of the person.
            status.state = .stopped(failure)
            return end(.failure(failure))
        }
        publish()
        publishLimits()
        releaseWaiters()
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
        let link = Link(client: client, target: new.target, direct: direct)
        links[new.id] = link
        link.limitWatcher = Task { [weak self] in
            for await limits in await client.limitUpdates() { await self?.changed(new.id, to: limits) }
        }
        let olds = direct == nil ? [] : Array(closings.values)
        link.watcher = Task { [weak self, direct] in
            let states = await client.states()
            for old in olds { await old.value }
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
            link.isStopped = false
            openings += 1
            link.opening = openings
            if link.target != .server { status.problem = nil }
            if case .computer(let address) = link.target, address.kind == .direct { isQuestionAnswered = true }
            feed(.opened(id))
            if chooser.active?.id == id { readAccess(over: link, id) }
        case .connecting:
            link.failure = nil
            // The session ended. A direct connection cannot get a new one.
            if link.isOpen {
                lost(id, problem)
            } else {
                publish()
                releaseWaiters()
            }
        case .waiting(let failure), .stopped(let failure):
            link.failure = failure
            if case .stopped = state { link.isStopped = true }
            if link.target == .server, link.isStopped, failure.isFinal {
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
        link.limitWatcher?.cancel()
        // The start can still run, and a start after the stop would connect again.
        let end = Task { [client = link.client, watcher = link.watcher] in
            await watcher?.value
            await client.stop()
            await client.connectionEnd()
        }
        guard link.direct != nil else { return }
        closings[id] = Task { [clock] in
            let (wait, done) = AsyncStream.makeStream(of: Void.self)
            let limit = Task {
                try? await clock.sleep(for: Self.closeTime)
                done.finish()
            }
            Task {
                await end.value
                done.finish()
            }
            for await _ in wait {}
            limit.cancel()
            closings[id] = nil
        }
    }

    private func readAccess(over link: Link, _ id: Int, waits: ArraySlice<Duration> = addressWaits[...]) {
        addressWait?.cancel()
        Task { [client = link.client] in
            let result: DirectAccess?
            do {
                result = try await DirectAccess.read(from: client)
            } catch RelayFailure.refused(Self.serverNeededCode, _) {
                return serverNeeded(id)
            } catch RelayFailure.refused("not_allowed", "") {
                // The person turned the direct route off on the computer.
                result = nil
            } catch RelayFailure.refused("failed", "no_address") {
                // The port is not open now. The saved addresses can work again later.
                return readAccessLater(id, waits)
            } catch {
                // For example a busy computer. The saved addresses can still work.
                return
            }
            // A late answer of an old route must not replace the answer of the present one.
            guard chooser.active?.id == id, result != record.access else { return }
            record.access = result
            setup.save(record)
            updateAddresses()
        }
    }

    private func readAccessLater(_ id: Int, _ waits: ArraySlice<Duration>) {
        guard isAppActive, chooser.active?.id == id, links[id]?.target == .server, let wait = waits.first
        else { return }
        addressWait?.cancel()
        addressWait = Task { [clock] in
            guard (try? await clock.sleep(for: wait)) != nil, !Task.isCancelled,
                chooser.active?.id == id, let link = links[id]
            else { return }
            readAccess(over: link, id, waits: waits.dropFirst())
        }
    }

    /// The computer runs no command on this direct link until it reached our server.
    private func serverNeeded(_ id: Int) {
        guard let link = links[id], link.target != .server else { return }
        link.isOpen = false
        report(.serverNeeded, of: link.target)
        close(id)
        feed(.serverNeeded(id))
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
        status = new
        guard new != published else { return }
        published = new
        for follower in followers.values { follower.yield(new) }
    }

    // MARK: Commands

    /// Sends a command over the present route, or over the server when it needs the server, and
    /// returns the answer. While that route opens, it waits for a short time.
    ///
    /// A command goes out again, with the same id, only when it did not run: it never left the
    /// phone, or the computer wants it over the server. After `.answerLost` the computer may have
    /// done the work, so the caller asks with `RemoteCommand.status(of:)`.
    public func send(_ command: RemoteCommand, timeout: Duration = .seconds(60)) async throws -> Data {
        let elapsed = clock.stopwatch()
        var needsServer = command.type.needsServer
        var refusal: RelayFailure?
        var tried: Set<Int> = []
        for _ in 1...Self.maxTries {
            guard let id = await nextLink(needsServer, notIn: tried, within: timeout - elapsed()),
                let link = links[id]
            else { break }
            tried.insert(link.opening)
            link.sends += 1
            defer {
                link.sends -= 1
                if link.isDraining, link.sends == 0 { close(id) }
            }
            do {
                return try await link.client.send(command, timeout: timeout - elapsed())
            } catch {
                let failure = RelayFailure(error)
                if case .refused(Self.serverNeededCode, let reason) = failure, link.target != .server {
                    if reason != Self.consentReason { serverNeeded(id) }
                    refusal = failure
                    needsServer = true
                } else if failure != .unreachable {
                    throw failure
                }
            }
        }
        throw noLink(needsServer, refusal)
    }

    /// Why a command found no route.
    private func noLink(_ needsServer: Bool, _ refusal: RelayFailure?) -> RelayFailure {
        let failure: RelayFailure
        if needsServer, isRunning, chooser.active != nil {
            failure = serverLink?.value.failure ?? .unreachable
        } else {
            switch status.state {
            case .waiting(let reason), .stopped(let reason): failure = reason
            case .connecting, .connected: failure = .unreachable
            }
        }
        // The computer works on the local network, so the text must say that the server is missing.
        guard needsServer, failure == .unreachable || failure == .offline else { return failure }
        if let refusal { return refusal }
        return status.kind == nil || status.kind == .server
            ? failure : .refused(code: Self.serverNeededCode, reason: Self.consentReason)
    }

    private var serverLink: (key: Int, value: Link)? {
        links.first { $0.value.target == .server && !$0.value.isDraining }
    }

    /// Waits for an open link that the command did not try.
    private func nextLink(_ needsServer: Bool, notIn tried: Set<Int>, within time: Duration) async -> Int? {
        let elapsed = clock.stopwatch()
        let limit = min(time, Self.nextRouteTime)
        var askedForServer = false
        while isRunning, elapsed() < limit {
            let id = needsServer ? serverLink?.key : chooser.active?.id
            if let id, let link = links[id], link.isOpen, !tried.contains(link.opening) { return id }
            if needsServer, status.kind != nil, status.kind != .server {
                if !askedForServer {
                    askedForServer = true
                    feed(.needServer)
                } else if serverLink?.value.failure != nil {
                    return nil
                }
            } else {
                switch status.state {
                case .waiting, .stopped: return nil
                case .connecting, .connected: break
                }
            }
            await nextChange(within: limit - elapsed())
        }
        return nil
    }

    /// Returns after the next change of the routes, or when the time is over.
    private func nextChange(within time: Duration) async {
        let id = UUID()
        let timer = Task { [clock] in
            guard (try? await clock.sleep(for: time)) != nil else { return }
            release(id)
        }
        defer { timer.cancel() }
        await withCheckedContinuation { waiters[id] = $0 }
    }

    private func release(_ id: UUID) { waiters.removeValue(forKey: id)?.resume() }

    private func releaseWaiters() {
        for id in waiters.keys { release(id) }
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
        case .event(let last, _): topics[name]?.lastEventID = last ?? topic.lastEventID
        }
        topic.updates.yield(update)
    }

    private func refused(_ failure: RelayFailure, _ name: String, _ token: UUID, _ id: Int) {
        guard let topic = topics[name], topic.token == token, topic.linkID == id, failure.isRefusal else { return }
        if case .refused(Self.serverNeededCode, let reason) = failure, reason != Self.consentReason,
            links[id]?.target != .server
        {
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
    func stopwatch() -> @Sendable () -> Duration {
        let start = now
        return { start.duration(to: now) }
    }
}
