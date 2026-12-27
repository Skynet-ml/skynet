import Foundation

public struct RunSetupRepository: Sendable, Equatable, Identifiable {
    public let fullName: String
    /// `nil` when the server did not say it.
    public let isPrivate: Bool?
    public var id: String { fullName.lowercased() }

    init?(_ json: SetupJSON) {
        guard let name = json["full_name"].text else { return nil }
        fullName = name
        isPrivate = json["private"].bool
    }

    init(fullName: String) {
        self.fullName = fullName
        isPrivate = nil
    }
}

struct RunSetupBranches: Sendable, Equatable {
    /// The server stops at this count.
    static let limit = 300

    let defaultBranch: String?
    let names: [String]

    init(_ json: SetupJSON) throws(RunSetupFailure) {
        guard let names = json["branches"].array?.compactMap(\.text) else { throw .unreadable }
        self.names = names
        defaultBranch = json["default_branch"].text
    }
}

/// A repository and a branch that the person used. The app keeps the list on the phone.
public struct RunSetupPick: Sendable, Equatable, Codable {
    public let repository: String
    public let branch: String

    public init(repository: String, branch: String) {
        self.repository = repository
        self.branch = branch
    }

    var id: String { repository.lowercased() }
}

@MainActor
public final class RepositoryPickerModel {
    public struct State: Sendable, Equatable {
        public internal(set) var search = ""
        public internal(set) var isLoading = false
        public internal(set) var problem: RunSetupProblem?
        /// The person can see more repositories than the server lists. A full `owner/name` finds the others.
        public internal(set) var isCapped = false
        /// The recent picks, newest first.
        public internal(set) var recent: [RunSetupPick]
        var found: [RunSetupRepository] = []
        var repositoryLimit = RepositoryPickerModel.page

        public internal(set) var repository: RunSetupRepository?
        public internal(set) var branchSearch = ""
        public internal(set) var isLoadingBranches = false
        public internal(set) var branchProblem: RunSetupProblem?
        /// The repository has more branches than the list. A typed name can be one of them.
        public internal(set) var areBranchesCapped = false
        public internal(set) var branch: String?
        var allBranches: [String]?
        var branchLimit = RepositoryPickerModel.page

        /// The repositories to show: recent ones first, then the last pushed.
        public var repositories: [RunSetupRepository] { Array(ordered.prefix(repositoryLimit)) }
        public var hasMoreRepositories: Bool { ordered.count > repositoryLimit }
        public var branches: [String] { Array(matchingBranches.prefix(branchLimit)) }
        public var hasMoreBranches: Bool { matchingBranches.count > branchLimit }
        /// The searched name, when it can be a branch that the list does not hold.
        public var typedBranch: String? {
            let name = branchSearch.trimmingCharacters(in: .whitespacesAndNewlines)
            return areBranchesCapped && !name.isEmpty && allBranches?.contains(name) == false ? name : nil
        }
        /// A repository with no commit has no branch, and no run can start from it.
        public var isRepositoryEmpty: Bool { allBranches?.isEmpty == true }

        public var pick: RunSetupPick? {
            guard let repository, let branch else { return nil }
            return RunSetupPick(repository: repository.fullName, branch: branch)
        }

        private var ordered: [RunSetupRepository] {
            var byID = Dictionary(found.map { ($0.id, $0) }) { first, _ in first }
            let needle = search.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            let first = recent.compactMap { pick -> RunSetupRepository? in
                if let known = byID.removeValue(forKey: pick.id) { return known }
                // The list holds the person's own repositories. A recent pick can be another public one.
                guard needle.isEmpty || pick.id.contains(needle) else { return nil }
                return RunSetupRepository(fullName: pick.repository)
            }
            return first + found.filter { byID.removeValue(forKey: $0.id) != nil }
        }

        private var matchingBranches: [String] {
            let needle = branchSearch.trimmingCharacters(in: .whitespacesAndNewlines)
            return (allBranches ?? []).filter {
                needle.isEmpty || $0.range(of: needle, options: .caseInsensitive) != nil
            }
        }
    }

    public private(set) var state: State {
        didSet { onChange?(state) }
    }
    public var onChange: ((State) -> Void)?
    var onNeedsGitHub: (() -> Void)?

    nonisolated static let page = 25
    /// The server reads one page of this size from GitHub.
    private static let serverLimit = 100
    private static let recentLimit = 5

    private let client: RunSetupClient
    private let pace: RunSetupPace
    private var loadNumber = 0
    private var branchNumber = 0

    public init(connection: any RunSetupConnection, recent: [RunSetupPick] = [], pace: RunSetupPace = .live) {
        client = RunSetupClient(connection: connection)
        self.pace = pace
        state = State(recent: recent)
    }

    public func load() async {
        await load(after: 0)
    }

    public func setSearch(_ text: String) async {
        guard text != state.search else { return }
        state.search = text
        state.repositoryLimit = Self.page
        // GitHub counts each request, so a search waits for the end of the typing.
        await load(after: 0.3)
    }

    public func showMoreRepositories() {
        state.repositoryLimit += Self.page
    }

    public func choose(_ repository: RunSetupRepository) async {
        if state.repository?.id != repository.id {
            state.branch = nil
            state.allBranches = nil
            state.areBranchesCapped = false
        }
        state.repository = repository
        state.branchSearch = ""
        state.branchLimit = Self.page
        branchNumber += 1
        let number = branchNumber
        state.isLoadingBranches = true
        state.branchProblem = nil
        do {
            let answer = try await client.branches(repository.fullName)
            guard number == branchNumber else { return }
            show(answer, of: repository)
        } catch {
            guard number == branchNumber else { return }
            state.branchProblem = problem(error)
        }
        state.isLoadingBranches = false
    }

    public func setBranchSearch(_ text: String) {
        state.branchSearch = text
        state.branchLimit = Self.page
    }

    public func showMoreBranches() {
        state.branchLimit += Self.page
    }

    public func chooseBranch(_ name: String) {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let known = state.allBranches, !name.isEmpty, known.contains(name) || state.areBranchesCapped
        else { return }
        state.branch = name
    }

    /// Puts the pick first in the recent list.
    func remember(_ pick: RunSetupPick) {
        state.recent = Array(([pick] + state.recent.filter { $0.id != pick.id }).prefix(Self.recentLimit))
    }

    private func load(after delay: Double) async {
        loadNumber += 1
        let number = loadNumber
        state.isLoading = true
        state.problem = nil
        if delay > 0 {
            try? await pace.sleep(delay)
            guard number == loadNumber else { return }
        }
        let search = state.search.trimmingCharacters(in: .whitespacesAndNewlines)
        do {
            let found = try await client.repositories(search: search)
            guard number == loadNumber else { return }
            state.found = found
            // A search looks only in the same first page, so it does not prove a complete list.
            if search.isEmpty { state.isCapped = found.count >= Self.serverLimit }
        } catch {
            guard number == loadNumber else { return }
            state.problem = problem(error)
        }
        state.isLoading = false
    }

    private func show(_ answer: RunSetupBranches, of repository: RunSetupRepository) {
        var names = answer.names
        if let first = answer.defaultBranch {
            names.removeAll { $0 == first }
            names.insert(first, at: 0)
        }
        state.allBranches = names
        state.areBranchesCapped = answer.names.count >= RunSetupBranches.limit
        let recent = state.recent.first { $0.id == repository.id }?.branch
        if let branch = state.branch, names.contains(branch) { return }
        state.branch = recent.flatMap { names.contains($0) ? $0 : nil } ?? answer.defaultBranch
    }

    private func problem(_ error: any Error) -> RunSetupProblem {
        let problem = RunSetupProblem(RunSetupFailure(error))
        if problem == .gitHubNeeded { onNeedsGitHub?() }
        return problem
    }
}
