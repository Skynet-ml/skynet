import Foundation

/// The person's link to GitHub.
struct GitHubLink: Sendable, Equatable {
    let isConnected: Bool
    /// GitHub no longer accepts the saved link.
    let isExpired: Bool
    let account: String?
    let canSignIn: Bool

    init(_ json: SetupJSON) throws(RunSetupFailure) {
        guard let connectors = json["connectors"].array,
            let link = connectors.first(where: { $0["provider"].string == "github" }),
            let connected = link["connected"].bool
        else { throw .unreadable }
        isExpired = connected && link["status"].string == "invalid"
        isConnected = connected && !isExpired
        account = link["account_label"].text
        canSignIn = link["oauth_available"].bool ?? false
    }
}

/// The address that ends the sign-in, for the installed variant of the app.
public struct GitHubCallback: Sendable, Equatable {
    public let scheme: String
    let client: String

    /// `nil` for a scheme that the server does not know.
    public init?(urlScheme: String) {
        switch urlScheme {
        case "skynet-ios": client = "ios"
        case "skynet-ios-staging": client = "ios-staging"
        default: return nil
        }
        scheme = urlScheme
    }

    enum Answer: Equatable {
        case finish(state: String, code: String)
        /// The person said no on GitHub, or GitHub refused.
        case declined
        /// An install that started on github.com returns no state. Only the server knows the result.
        case unknown
        /// Not an answer to this sign-in.
        case foreign
    }

    func read(_ url: URL, expectedState: String) -> Answer {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
            parts.scheme?.lowercased() == scheme, parts.host == "connectors", parts.path == "/callback",
            parts.user == nil, parts.password == nil, parts.port == nil
        else { return .foreign }
        var fragment = URLComponents()
        fragment.percentEncodedQuery = parts.percentEncodedFragment
        let items = (parts.queryItems ?? []) + (fragment.queryItems ?? [])
        func values(_ names: [String]) -> [String] {
            items.filter { names.contains($0.name) }.compactMap(\.value).filter { !$0.isEmpty }
        }
        let states = values(RunSetupContract.callbackState)
        let codes = values(RunSetupContract.callbackCode)
        guard states.count <= 1, codes.count <= 1 else { return .foreign }
        if let state = states.first, state != expectedState { return .foreign }
        if !values(RunSetupContract.callbackError).isEmpty { return .declined }
        guard let state = states.first else { return .unknown }
        guard let code = codes.first else { return .declined }
        return .finish(state: state, code: code)
    }

    static func state(in url: URL) -> String? {
        URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?
            .first { $0.name == "state" }?.value.flatMap { $0.isEmpty ? nil : $0 }
    }
}

/// The system sign-in sheet.
@MainActor
public protocol GitHubSignInSheet {
    /// Returns the callback address, or `nil` when the person closed the sheet.
    func open(_ url: URL, callbackScheme: String) async throws -> URL?
}

/// The connection to GitHub, and the sign-in that makes it.
@MainActor
public final class GitHubConnectModel {
    public enum Notice: Sendable, Equatable {
        case cancelled
        case declined
        /// The answer did not belong to this sign-in. Nothing was connected.
        case wrongAnswer
        case notConnectedYet
        case failed(RunSetupProblem)
    }

    public struct State: Sendable, Equatable {
        /// `nil` until the server said it.
        public internal(set) var isConnected: Bool?
        public internal(set) var isExpired = false
        public internal(set) var account: String?
        public internal(set) var canSignIn = true
        public internal(set) var isBusy = false
        public internal(set) var notice: Notice?
        /// The view shows "Connected? Check again".
        public internal(set) var offersCheck = false
    }

    public private(set) var state = State() {
        didSet { onChange?(state) }
    }
    public var onChange: ((State) -> Void)?
    var onConnected: (() -> Void)?

    private let client: RunSetupClient
    private let callback: GitHubCallback
    private let sheet: any GitHubSignInSheet
    private var readNumber = 0

    public init(connection: any RunSetupConnection, callback: GitHubCallback, sheet: any GitHubSignInSheet) {
        client = RunSetupClient(connection: connection)
        self.callback = callback
        self.sheet = sheet
    }

    public func check() async {
        guard !state.isBusy else { return }
        let wasOffered = state.offersCheck
        state.notice = nil
        let result = await read()
        guard case .some(let result) = result else { return }
        switch result {
        case .success(let link):
            if !link.isConnected, wasOffered { state.notice = .notConnectedYet }
        case .failure(let failure):
            state.notice = .failed(RunSetupProblem(failure))
        }
    }

    public func signIn() async {
        guard !state.isBusy else { return }
        state.isBusy = true
        state.notice = nil
        state.offersCheck = false
        // An older read must not write over the result of this sign-in.
        readNumber += 1
        let notice = await signInResult()
        state.isBusy = false
        state.notice = state.isConnected == true ? nil : notice
    }

    /// The server lost the link while the person was at a later step.
    func connectionLost() {
        readNumber += 1
        state.isConnected = false
        state.isExpired = true
    }

    /// Returns what to say when the person is not connected after it.
    private func signInResult() async -> Notice? {
        let answer: GitHubCallback.Answer?
        do {
            let url = try await client.gitHubSignInURL(callback)
            // With no state in the address, no answer can be tied to this sign-in.
            guard let expected = GitHubCallback.state(in: url) else { return .failed(.other(status: nil)) }
            answer = try await sheet.open(url, callbackScheme: callback.scheme)
                .map { callback.read($0, expectedState: expected) }
        } catch {
            return .failed(RunSetupProblem(RunSetupFailure(error)))
        }
        switch answer {
        case .finish(let state, let code):
            do {
                show(try await client.finishGitHub(state: state, code: code))
                return .notConnectedYet
            } catch {
                // The code works one time, so a lost answer is not sent again. The connection tells.
                let failure = RunSetupFailure(error)
                if failure.leavesResultOpen { await readAfterSheet() }
                return .failed(RunSetupProblem(failure))
            }
        case .foreign:
            return .wrongAnswer
        case .declined:
            return .declined
        case .unknown, nil:
            // After an install on github.com the sheet can stay on a web page, and the person closes it.
            await readAfterSheet()
            return answer == nil ? .cancelled : .notConnectedYet
        }
    }

    private func readAfterSheet() async {
        _ = await read()
        state.offersCheck = state.isConnected != true
    }

    /// `nil` when a newer read or sign-in replaced this one.
    private func read() async -> Result<GitHubLink, RunSetupFailure>? {
        readNumber += 1
        let number = readNumber
        do {
            let link = try await client.gitHubLink()
            guard number == readNumber else { return nil }
            show(link)
            return .success(link)
        } catch {
            return number == readNumber ? .failure(RunSetupFailure(error)) : nil
        }
    }

    private func show(_ link: GitHubLink) {
        state.isConnected = link.isConnected
        state.isExpired = link.isExpired
        state.account = link.account
        state.canSignIn = link.canSignIn
        if link.isConnected {
            state.offersCheck = false
            onConnected?()
        }
    }
}

public struct RunSetupOpenRun: Sendable, Equatable, Identifiable {
    public let id: String
    public let name: String?
}

/// Disconnect GitHub in Account.
@MainActor
public final class GitHubDisconnectModel {
    public struct State: Sendable, Equatable {
        /// The confirmation shows while this is not `nil`.
        public internal(set) var prompt: Prompt?
        public internal(set) var isBusy = false
        public internal(set) var isDisconnected = false
        public internal(set) var problem: RunSetupProblem?
    }

    public enum Prompt: Sendable, Equatable {
        case loading
        /// The runs that work now or are paused. They need the connection.
        case ready(runs: [RunSetupOpenRun])
        /// The list did not load. The person can still disconnect, but the text must say this.
        case runsUnknown
    }

    public private(set) var state = State() {
        didSet { onChange?(state) }
    }
    public var onChange: ((State) -> Void)?

    private let client: RunSetupClient
    private let me: String
    private var askNumber = 0

    public init(connection: any RunSetupConnection, me: String) {
        client = RunSetupClient(connection: connection)
        self.me = me
    }

    public func ask() async {
        guard !state.isBusy else { return }
        askNumber += 1
        let number = askNumber
        state.problem = nil
        state.prompt = .loading
        let runs = try? await client.openRuns(me: me)
        guard number == askNumber else { return }
        state.prompt = runs.map { .ready(runs: $0) } ?? .runsUnknown
    }

    public func dismiss() {
        askNumber += 1
        state.prompt = nil
    }

    public func confirm() async {
        guard !state.isBusy, let prompt = state.prompt, prompt != .loading else { return }
        dismiss()
        state.isBusy = true
        do {
            state.isDisconnected = try await !client.disconnectGitHub().isConnected
        } catch {
            // The server can have done it. Only the connection tells.
            let link = try? await client.gitHubLink()
            state.isDisconnected = link.map { !$0.isConnected && !$0.isExpired } ?? false
            if !state.isDisconnected { state.problem = RunSetupProblem(RunSetupFailure(error)) }
        }
        state.isBusy = false
    }
}
