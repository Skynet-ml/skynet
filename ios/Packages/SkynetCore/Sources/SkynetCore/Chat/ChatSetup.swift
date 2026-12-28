import Foundation

/// Where a new chat works. Every part is optional. The server keeps it from the chat's first message on.
public struct ChatPlace: Sendable, Equatable {
    /// `owner/name` on GitHub.
    public var repository: String?
    /// Nil is the repository's default branch.
    public var branch: String?
    /// Nil is the person's default environment.
    public var environmentID: String?

    public init(repository: String? = nil, branch: String? = nil, environmentID: String? = nil) {
        self.repository = repository
        self.branch = branch
        self.environmentID = environmentID
    }

    var fields: [String: ChatJSON] {
        var fields: [String: ChatJSON] = [:]
        if let repository {
            fields["workspace"] = .object([
                "repo_provider": .string("github"), "repository": .string(repository), "repo_path": .null,
                "repo_branch": branch.map(ChatJSON.string) ?? .null,
            ])
        }
        fields["environment_id"] = environmentID.map(ChatJSON.string)
        return fields
    }
}

/// How much the agent asks before it acts, from strict to free.
public enum ChatTrustMode: String, Sendable, CaseIterable {
    case supervised
    case autoAcceptEdits = "auto_accept_edits"
    case auto
    case fullAccess = "full_access"

    /// The web's default.
    public static let standard = supervised
    /// The catalog keys of the name and of the explanation. The words are the web's.
    public var nameKey: String { "mobile.composer.trust.\(rawValue)" }
    public var explanationKey: String { "\(nameKey).text" }
}

/// A model that runs on Skynet credit, or on a saved key of the person.
public struct ChatModelChoice: Sendable, Equatable, Identifiable {
    /// What a send names as its model. A model on a key has the form `<provider>::<model>`, as in the desktop app:
    /// the server runs it on that key only.
    public let id: String
    /// The provider of the key that pays; nil for Skynet credit.
    public let keyProvider: String?
    public let name: String
    public let provider: String
    /// The effort levels that the person can pick, weakest first; empty when the model has none.
    public let efforts: [String]
    /// The level that the server uses when the person picks none.
    public let defaultEffort: String?
    /// One of the newest models of a leading lab; a picker lists these first.
    public let isFeatured: Bool
    /// The model that runs when the person picks none.
    public let isDefault: Bool

    private static let levels = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]

    private static let keySeparator = "::"
    /// The server stores the pick with the answer, and refuses a longer one.
    private static let longestKeyPick = 128

    /// The name of the key that pays; nil for Skynet credit.
    public var keyName: String? { keyProvider.map(KeyProvider.name) }

    /// Reads one row of `/models` or, with `onKey`, of `/billing/byok/models`.
    init?(_ json: ChatJSON, onKey: Bool = false) {
        // A model with a stored key runs on that key and not on credit.
        guard let object = json.object, let id = object["value"]?.string, !id.isEmpty,
            object["available"]?.bool == true
        else { return nil }
        keyProvider = object["byok_provider"]?.string
        guard (keyProvider != nil) == onKey else { return nil }
        let prefix = keyProvider.map { $0 + Self.keySeparator } ?? ""
        // The server sends the form with the key already for a custom endpoint.
        self.id = id.hasPrefix(prefix) ? id : prefix + id
        guard !onKey || self.id.unicodeScalars.count <= Self.longestKeyPick else { return nil }
        name = object["display_name"]?.string ?? object["label"]?.string ?? id
        provider = object["provider"]?.string ?? ""
        isFeatured = object["featured"]?.bool ?? false
        isDefault = object["is_default"]?.bool ?? false
        let listed = object["reasoning_efforts"]?.array?.compactMap(\.string)
        let known = (listed ?? Self.familyEfforts(id)).filter(Self.levels.contains)
        let hasControl = object["supports_thinking"]?.bool == true && known.contains { $0 != "none" }
        efforts = hasControl ? known : []
        defaultEffort =
            object["reasoning_default_enabled"]?.bool == true
            ? object["default_reasoning_effort"]?.string
            : listed?.first { Self.levels.firstIndex(of: $0) ?? -1 >= 2 }
    }

    /// The model of a stored chat, before its list is here. Nil for a model on Skynet credit.
    init?(storedOnKey id: String) {
        guard let separator = id.range(of: Self.keySeparator), separator.lowerBound > id.startIndex,
            separator.upperBound < id.endIndex
        else { return nil }
        let model = id[separator.upperBound...]
        self.id = id
        keyProvider = String(id[..<separator.lowerBound])
        name = String(model.split(separator: "/").last ?? model)
        provider = ""
        (efforts, defaultEffort, isFeatured, isDefault) = ([], nil, false, false)
    }

    /// The web's levels for a model whose provider names none.
    private static func familyEfforts(_ id: String) -> [String] {
        if id.contains("anthropic/claude") { return ["low", "medium", "high", "xhigh", "max"] }
        if id.contains("openai/") { return ["none", "low", "medium", "high", "xhigh"] }
        return ["low", "medium", "high"]
    }
}

/// The model that the person picked in a chat, for the time when its page is closed.
public struct ChatModelPick: Sendable, Equatable {
    /// Nil is "Auto". That is a pick too.
    let model: ChatModelChoice?
    let effort: String?
    /// The stored message of the newest turn that this phone started with the pick; nil before such a turn.
    var turn: Int?
}

public struct ChatRepository: Sendable, Equatable, Identifiable {
    /// `owner/name`.
    public let id: String
    public let isPrivate: Bool
    public let defaultBranch: String?

    init?(_ json: ChatJSON) {
        guard let object = json.object, let id = object["full_name"]?.string, !id.isEmpty else { return nil }
        self.id = id
        isPrivate = object["private"]?.bool ?? false
        defaultBranch = object["default_branch"]?.string
    }

    /// The `owner/name` that the person typed. The list does not hold each repository that they can use.
    public static func typed(_ search: String) -> String? {
        let name = search.trimmingCharacters(in: .whitespacesAndNewlines)
        return name.wholeMatch(of: /[A-Za-z0-9-]+\/[A-Za-z0-9._-]+/) == nil ? nil : name
    }
}

public struct ChatBranches: Sendable, Equatable {
    public let standard: String?
    public let names: [String]
}

/// An environment of the person. The answer of the server also has its variables; the app never keeps them.
public struct ChatEnvironment: Sendable, Equatable, Identifiable {
    public let id: String
    public let name: String
    public let isDefault: Bool

    init?(_ json: ChatJSON) {
        guard let object = json.object, let id = object["id"]?.string, !id.isEmpty else { return nil }
        self.id = id
        name = object["name"]?.string ?? ""
        isDefault = object["is_default"]?.bool ?? false
    }
}

/// The lists that a new chat picks from.
@MainActor
public final class ChatSetupModel {
    public enum Load<Value: Sendable & Equatable>: Sendable, Equatable {
        case none, loading
        case ready(Value)
        case failed(ChatFailure)
        /// The person must connect GitHub first. A chat with no repository still works.
        case notConnected
        /// The link to GitHub ended, and the person must connect it again.
        case expired
    }

    public struct State: Sendable, Equatable {
        public internal(set) var models = Load<[ChatModelChoice]>.none
        /// The models that the person's own keys pay for.
        public internal(set) var keyModels = Load<[ChatModelChoice]>.none
        public internal(set) var environments = Load<[ChatEnvironment]>.none
        public internal(set) var repositories = Load<[ChatRepository]>.none
        public internal(set) var branches = Load<ChatBranches>.none
        /// The repository that `branches` belongs to.
        public internal(set) var branchesOf: String?
    }

    public private(set) var state = State() {
        didSet { onChange?(state) }
    }
    public var onChange: ((State) -> Void)?

    private let client: ChatHistoryClient
    private let pace: ChatPace
    /// The newest request of each list. The answer of an older one is dropped.
    private var newest: [PartialKeyPath<State>: Int] = [:]

    /// The history client sends any short JSON request.
    public init(client: ChatHistoryClient, pace: ChatPace = .live) {
        self.client = client
        self.pace = pace
    }

    public func loadModels() async {
        await load(\.models, "/models") { $0["models"]?.array?.compactMap { ChatModelChoice($0) } }
    }

    /// The server asks each provider, so it can take some seconds.
    public func loadKeyModels() async {
        // Without `chat`, the answer has no models of a custom endpoint.
        await load(\.keyModels, "/billing/byok/models", [("chat", "true")]) {
            $0["models"]?.array?.compactMap { ChatModelChoice($0, onKey: true) }
        }
    }

    public func loadEnvironments() async {
        await load(\.environments, "/agent/environments") {
            $0["environments"]?.array?.compactMap(ChatEnvironment.init)
        }
    }

    /// The repositories, newest push first. Call it for each change of the search, and after GitHub is connected.
    public func loadRepositories(search: String = "") async {
        await load(
            \.repositories, "/connectors/github/repos", [("search", search.isEmpty ? nil : search)],
            after: search.isEmpty ? 0 : ChatPace.typing
        ) { $0["repositories"]?.array?.compactMap(ChatRepository.init) }
    }

    public func loadBranches(of repository: String) async {
        state.branchesOf = repository
        await load(\.branches, "/connectors/github/branches", [("repo", repository)]) {
            guard let names = $0["branches"]?.array?.compactMap(\.string) else { return nil }
            return ChatBranches(standard: $0["default_branch"]?.string, names: names)
        }
    }

    private func load<Value>(
        _ list: WritableKeyPath<State, Load<Value>>, _ path: String, _ query: [(String, String?)] = [],
        after wait: Double = 0, _ read: ([String: ChatJSON]) -> Value?
    ) async {
        let number = newest[list, default: 0] + 1
        newest[list] = number
        state[keyPath: list] = .loading
        let result: Load<Value>
        do {
            if wait > 0 { try await pace.sleep(wait) }
            guard newest[list] == number else { return }
            let answer = try await client.send("GET", path, query: query)
            result = answer.object.flatMap(read).map { .ready($0) } ?? .failed(.unreadable)
        } catch {
            result =
                switch ChatFailure(error) {
                // A page that closed is no failure of the server.
                case _ where Task.isCancelled: .none
                case .refused(_, "connectors.not_connected"): .notConnected
                case .refused(_, "connectors.expired"), .refused(_, "connectors.reconnect_required"): .expired
                case let failure: .failed(failure)
                }
        }
        if newest[list] == number { state[keyPath: list] = result }
    }
}
