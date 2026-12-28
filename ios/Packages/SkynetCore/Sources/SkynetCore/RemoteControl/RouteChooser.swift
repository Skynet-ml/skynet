enum RouteTarget: Hashable, Sendable {
    case server
    case computer(ComputerAddress)
}

/// Decides which routes are open and which one carries the messages. It has no clock and no
/// network: the caller reports events and does the actions.
///
/// The server opens at the same time as the first direct try. Direct addresses are tried one
/// after the other. A direct route that opens always replaces the server. While it is active, the
/// server opens only for a command that needs it, and then waits as a second route.
struct RouteChooser {
    /// One connection. A new try of the same address is another link, so a late answer of the
    /// old one changes nothing.
    struct Link: Equatable {
        let id: Int
        let target: RouteTarget

        var isServer: Bool { target == .server }
    }

    enum Timer: CaseIterable {
        /// The end of one direct try.
        case attempt
        /// The next direct tries.
        case search
        /// A direct route that ends before this comes and goes.
        case settled
        /// A direct route that lives this long is good.
        case stable
    }

    enum Event {
        /// The app opened, or the person tries again.
        case start
        /// The app is in front again. An open stream can be dead with no error.
        case foreground
        case networkChanged(String?)
        case background
        case stop
        /// A command must go over the server.
        case needServer
        /// The addresses that the phone may use now.
        case addresses([ComputerAddress])
        case opened(Int)
        /// A direct link is gone. The server link tries again by itself.
        case failed(Int)
        /// The computer takes no command on a direct link until it reached our server.
        case serverNeeded(Int)
        case timer(Timer)
    }

    enum Action: Equatable {
        case open(Link)
        /// The server link must try now. After a change of the network its connection is dead.
        case retry(Int, isNewNetwork: Bool)
        /// Checks if a direct link still answers. If not, it fails.
        case probe(Int)
        /// New commands and events go over this link.
        case use(Int)
        /// The link gets the answers that it waits for, then it closes.
        case drain(Int)
        case close(Int)
        case schedule(Timer, Duration)
        case cancel(Timer)
    }

    static let attemptTime = Duration.seconds(2)
    static let searchTime = Duration.seconds(60)
    static let settledTime = Duration.seconds(30)
    /// The wait after a direct route that did not settle.
    static let flapTime = Duration.seconds(300)
    static let stableTime = Duration.seconds(300)

    private(set) var active: Link?
    /// The last direct address that worked, by network.
    private(set) var lastGood: [String: ComputerAddress]
    /// True until each direct address had its first try after a start, a change or a loss.
    private(set) var isSearching = false

    private var server: Link?
    private var isServerOpen = false
    private(set) var attempt: Link?
    private var queue: [ComputerAddress] = []
    private var addresses: [ComputerAddress] = []
    private var network: String?
    private var isRunning = false
    /// True while the search waits after the loss of a direct route. The wait grows when the
    /// route comes and goes, so an open server route must not make it shorter.
    private var waitsAfterLoss = false
    private var isSettled = false
    /// True after the direct route came and went. The phone then stays on the server for a longer
    /// time, but only while the server route is open. A change of the network or of the addresses
    /// ends this wait too.
    private var isFlapping = false
    /// True after a change of the network. The loss of the direct route then says nothing about it.
    private var isNetworkNew = false
    private var isNetworkKnown = false
    private var wasPaused = false
    private var backoff: RelayBackoff
    private var nextID = 0
    private var actions: [Action] = []

    init(lastGood: [String: ComputerAddress] = [:], random: @escaping @Sendable () -> Double) {
        self.lastGood = lastGood
        backoff = RelayBackoff(random: random)
    }

    private var isDirect: Bool { active.map { !$0.isServer } ?? false }

    mutating func handle(_ event: Event) -> [Action] {
        actions = []
        switch event {
        case .start, .foreground:
            isRunning = true
            if case .foreground = event { wasPaused = true }
            backoff.reset()
            if isDirect, let active {
                actions.append(.probe(active.id))
            } else {
                openServer(isNewNetwork: wasPaused)
                if !isFlapping || !isServerOpen { search() }
            }
            wasPaused = false
        case .networkChanged(let new):
            guard new != network || !isNetworkKnown else { break }
            let isFirst = !isNetworkKnown
            isNetworkKnown = true
            network = new
            isFlapping = false
            guard isRunning else { break }
            backoff.reset()
            // A direct route can still work. It stays while it answers.
            if isDirect, let active {
                isNetworkNew = true
                actions.append(.probe(active.id))
            }
            openServer(isNewNetwork: !isFirst)
            search()
        case .needServer:
            if isRunning { openServer() }
        case .background:
            pause()
        case .stop:
            isFlapping = false
            pause()
            if let server { actions.append(.close(server.id)) }
            server = nil
            isServerOpen = false
            active = nil
        case .addresses(let new):
            change(to: new)
        case .opened(let id):
            opened(id)
        case .failed(let id):
            failed(id)
        case .serverNeeded(let id):
            guard isDirect, id == active?.id else { break }
            // The next direct route would get the same answer.
            isSettled = false
            isNetworkNew = false
            failed(id)
        case .timer(.attempt):
            guard let attempt else { break }
            actions.append(.close(attempt.id))
            tryNext()
        case .timer(.search):
            waitsAfterLoss = false
            isFlapping = false
            if isRunning { beginTries() }
        case .timer(.settled):
            isSettled = true
        case .timer(.stable):
            backoff.reset()
        }
        return actions
    }

    private mutating func pause() {
        isRunning = false
        wasPaused = true
        isSearching = false
        waitsAfterLoss = isFlapping
        queue = []
        if let attempt { actions.append(.close(attempt.id)) }
        attempt = nil
        if isDirect, let active {
            actions.append(.close(active.id))
            self.active = nil
        }
        actions += Timer.allCases.filter { $0 != .search || !isFlapping }.map(Action.cancel)
    }

    private mutating func change(to new: [ComputerAddress]) {
        guard new != addresses else { return }
        let hadAddresses = !addresses.isEmpty
        addresses = new
        isFlapping = false
        guard isRunning else { return }
        if new.isEmpty, hadAddresses, isDirect, let active {
            // The person turned the direct route off. This does not wait for the server.
            actions.append(.close(active.id))
            leaveDirect()
        }
        if !isDirect { search() }
    }

    private mutating func opened(_ id: Int) {
        if id == server?.id {
            let wasOpen = isServerOpen
            isServerOpen = true
            // An active direct route stays. The server then takes only the commands that need it.
            guard !isDirect else { return }
            if active != server {
                actions.append(.use(id))
                active = server
            }
            guard attempt == nil, !addresses.isEmpty else { return }
            if isFlapping, !wasOpen {
                actions.append(.schedule(.search, Self.flapTime))
            } else if !waitsAfterLoss {
                actions.append(.schedule(.search, Self.searchTime))
            }
        } else if let link = attempt, id == link.id, case .computer(let address) = link.target {
            if let network { lastGood[network] = address }
            attempt = nil
            queue = []
            isSearching = false
            actions += [.cancel(.attempt), .cancel(.search), .use(id)]
            if let active, active != server { actions.append(.drain(active.id)) }
            if let server { actions.append(.drain(server.id)) }
            server = nil
            isServerOpen = false
            active = link
            isSettled = false
            isNetworkNew = false
            actions += [.schedule(.settled, Self.settledTime), .schedule(.stable, Self.stableTime)]
        }
    }

    private mutating func failed(_ id: Int) {
        if id == attempt?.id {
            tryNext()
        } else if id == server?.id {
            let wasOpen = isServerOpen
            isServerOpen = false
            if active == server { active = nil }
            if wasOpen, isRunning, !isDirect, attempt == nil, isFlapping || !waitsAfterLoss { search() }
        } else if id == active?.id {
            leaveDirect()
            guard attempt == nil else { return }
            if isNetworkNew { return search() }
            waitsAfterLoss = true
            isFlapping = !isSettled
            actions.append(.schedule(.search, isFlapping && isServerOpen ? Self.flapTime : backoff.next()))
        }
    }

    /// The server takes over at once when it is open.
    private mutating func leaveDirect() {
        actions += [.cancel(.settled), .cancel(.stable)]
        active = isServerOpen ? server : nil
        if let active { actions.append(.use(active.id)) } else { openServer() }
    }

    private mutating func openServer(isNewNetwork: Bool = false) {
        if let server {
            if !isServerOpen || isNewNetwork { actions.append(.retry(server.id, isNewNetwork: isNewNetwork)) }
        } else {
            let link = makeLink(.server)
            server = link
            actions.append(.open(link))
        }
    }

    /// Tries all addresses now.
    private mutating func search() {
        waitsAfterLoss = false
        isFlapping = false
        isSearching = true
        actions.append(.cancel(.search))
        if let attempt { actions.append(.close(attempt.id)) }
        beginTries()
    }

    private mutating func beginTries() {
        let last = network.flatMap { lastGood[$0] }
        queue = addresses.filter { $0 == last }
            + addresses.filter { $0 != last && $0.kind == .direct }
            + addresses.filter { $0 != last && $0.kind != .direct }
        if case .computer(let current) = active?.target {
            // Only the local network is better than a direct route that still works.
            queue = current.kind == .direct ? [] : queue.filter { $0.kind == .direct }
        }
        tryNext()
    }

    private mutating func tryNext() {
        attempt = nil
        if queue.isEmpty {
            isSearching = false
            actions.append(.cancel(.attempt))
            guard !isDirect, !addresses.isEmpty else { return }
            actions.append(.schedule(.search, isServerOpen ? Self.searchTime : backoff.next()))
        } else {
            let link = makeLink(.computer(queue.removeFirst()))
            attempt = link
            actions += [.open(link), .schedule(.attempt, Self.attemptTime)]
        }
    }

    private mutating func makeLink(_ target: RouteTarget) -> Link {
        nextID += 1
        return Link(id: nextID, target: target)
    }
}
