enum RouteTarget: Hashable, Sendable {
    case server
    case computer(ComputerAddress)
}

/// Decides which routes are open and which one carries the messages. It has no clock and no
/// network: the caller reports events and does the actions.
///
/// The server opens at the same time as the first direct try. Direct addresses are tried one
/// after the other. A direct route that opens always replaces the server.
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
        /// A direct route that lives this long is good.
        case stable
    }

    enum Event {
        /// The app opened, or the person tries again.
        case start
        case networkChanged(String?)
        case background
        case stop
        /// The addresses that the phone may use now.
        case addresses([ComputerAddress])
        case opened(Int)
        /// A direct link is gone. The server link tries again by itself.
        case failed(Int)
        case timer(Timer)
    }

    enum Action: Equatable {
        case open(Link)
        /// The server link waits for its next try. It must try now.
        case retry(Int)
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
        case .start:
            isRunning = true
            backoff.reset()
            if !isDirect {
                openServer()
                search()
            }
        case .networkChanged(let new):
            guard new != network else { break }
            network = new
            guard isRunning else { break }
            backoff.reset()
            // A direct route can still work. It stays until another one is open.
            openServer()
            search()
        case .background:
            pause()
        case .stop:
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
        case .timer(.attempt):
            guard let attempt else { break }
            actions.append(.close(attempt.id))
            tryNext()
        case .timer(.search):
            waitsAfterLoss = false
            if isRunning { beginTries() }
        case .timer(.stable):
            backoff.reset()
        }
        return actions
    }

    private mutating func pause() {
        isRunning = false
        isSearching = false
        waitsAfterLoss = false
        queue = []
        if let attempt { actions.append(.close(attempt.id)) }
        attempt = nil
        if isDirect, let active {
            actions.append(.close(active.id))
            self.active = nil
        }
        actions += Timer.allCases.map(Action.cancel)
    }

    private mutating func change(to new: [ComputerAddress]) {
        guard new != addresses else { return }
        let hadAddresses = !addresses.isEmpty
        addresses = new
        guard isRunning else { return }
        if new.isEmpty, hadAddresses, isDirect, let active {
            // The person turned the direct route off. This does not wait for the server.
            actions += [.close(active.id), .cancel(.stable)]
            self.active = nil
            openServer()
        }
        if !isDirect { search() }
    }

    private mutating func opened(_ id: Int) {
        if id == server?.id {
            isServerOpen = true
            if active != server {
                // A direct route is here only after a network change, and nobody knows if it works.
                if let active { actions += [.use(id), .drain(active.id), .cancel(.stable)] }
                else { actions.append(.use(id)) }
                active = server
            }
            if attempt == nil, !waitsAfterLoss, !addresses.isEmpty {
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
            actions.append(.schedule(.stable, Self.stableTime))
        }
    }

    private mutating func failed(_ id: Int) {
        if id == attempt?.id {
            tryNext()
        } else if id == server?.id {
            let wasOpen = isServerOpen
            isServerOpen = false
            if active == server { active = nil }
            if wasOpen, isRunning, attempt == nil, !waitsAfterLoss { search() }
        } else if id == active?.id {
            active = nil
            actions.append(.cancel(.stable))
            openServer()
            if attempt == nil {
                waitsAfterLoss = true
                actions.append(.schedule(.search, backoff.next()))
            }
        }
    }

    private mutating func openServer() {
        if let server {
            if !isServerOpen { actions.append(.retry(server.id)) }
        } else {
            let link = makeLink(.server)
            server = link
            actions.append(.open(link))
        }
    }

    /// Tries all addresses now.
    private mutating func search() {
        waitsAfterLoss = false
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
        tryNext()
    }

    private mutating func tryNext() {
        attempt = nil
        if queue.isEmpty {
            isSearching = false
            actions.append(.cancel(.attempt))
            guard !addresses.isEmpty else { return }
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
