import Foundation
import SkynetCore
import Testing

@testable import Skynet

/// Calls that a test answers later, in any order.
@MainActor
final class Calls<Input, Output: Sendable> {
    private(set) var inputs: [Input] = []
    private var waiting: [Int: CheckedContinuation<Output, any Error>] = [:]
    /// Answers each call at once.
    var answer: ((Input) throws -> Output)?

    func call(_ input: Input) async throws -> Output {
        inputs.append(input)
        if let answer { return try answer(input) }
        let number = inputs.count - 1
        return try await withCheckedThrowingContinuation { waiting[number] = $0 }
    }

    /// Waits for call number `number`, then answers it.
    func finish(_ number: Int, _ result: Result<Output, any Error>) async {
        await eventually("call \(number) arrives") { waiting[number] != nil }
        waiting.removeValue(forKey: number)?.resume(with: result)
    }
}

@MainActor
final class FakeNewChatLink: ComputerNewChatLink {
    let stream = AsyncStream<ComputerNewChatEvent>.makeStream()
    let reports = Calls<Void, ComputerNewChatReport>()
    let starts = Calls<ComputerNewChatRequest, String>()
    let results = Calls<String, ComputerNewChatResult>()
    var retries = 0

    func events() async -> AsyncStream<ComputerNewChatEvent> { stream.stream }
    func retry() async { retries += 1 }
    func report() async throws -> ComputerNewChatReport { try await reports.call(()) }
    func start(_ request: ComputerNewChatRequest) async throws -> String { try await starts.call(request) }
    func result(of clientTurnID: String) async throws -> ComputerNewChatResult { try await results.call(clientTurnID) }
    func emit(_ state: RelayState) { stream.continuation.yield(.state(state)) }
}

extension ComputerNewChatReport {
    /// A computer with each payer. The limit is `auto`.
    static let full = ComputerNewChatReport(
        clis: [CLI(id: "codex", name: "Codex"), CLI(id: "claude", name: "Claude Code")],
        accounts: [
            Account(id: "a1", cliID: "codex", name: "Work", isDefault: true),
            Account(id: "a2", cliID: "codex", name: "Home"),
        ],
        keys: [Key(id: "k1", label: "OpenRouter", lastCharacters: "1234")],
        models: [
            Model(
                id: "codex/big", name: "Big", payer: .cli("codex"), efforts: ["low", "high"], hasFastAnswers: true,
                hasPlanMode: true),
            Model(id: "claude/one", name: "One", payer: .cli("claude"), efforts: ["low"]),
            Model(id: "credit/one", name: "Agent", payer: .credit, efforts: ["low"], hasPlanMode: true),
            Model(id: "key/one", name: "Agent", payer: .key("k1")),
        ],
        folders: [Folder(id: "f1", name: "Site"), Folder(id: "f2", name: "Notes")],
        repositories: [
            Repository(id: "r1", name: "me/app", branches: ["main", "next"], defaultBranch: "main"),
            Repository(id: "r2", name: "me/old", branches: ["one"], defaultBranch: nil),
        ],
        highestMode: .auto, defaultMode: .supervised, defaultModel: "codex/big")
}

/// The sheet with one paired computer that is online, `c1`, and one that is offline, `c2`.
@MainActor
final class NewChatWorld {
    let world = World()
    var memory: FakeNewChatMemory { world.newChatMemory }
    var links: [FakeNewChatLink] = []
    private(set) var model: ComputerNewChatModel
    private let make: Maker

    /// The model needs the closure before `self` exists.
    @MainActor private final class Maker { var links: () -> FakeNewChatLink = { FakeNewChatLink() } }

    init(hasConsent: Bool = true) {
        let make = Maker()
        self.make = make
        world.store.saved = [
            World.studio, SavedComputer(id: "c2", name: "Laptop", keys: Data([2])),
            SavedComputer(id: "c4", name: "Tower", keys: Data([4])),
        ]
        world.add("c1", "Studio")
        world.add("c2", "Laptop", isOnline: false)
        world.add("c3", "Not paired")
        world.add("c4", "Tower")
        model = ComputerNewChatModel(
            computers: ComputersModel(services: world.services), hasConsent: hasConsent,
            language: "he", timeZone: "Asia/Jerusalem",
            // As in the app: a locked key gives no connection.
            connect: { [services = world.services] in services.unlock.isOpen($0.id) ? make.links() : nil })
        make.links = { [unowned self] in
            let link = FakeNewChatLink()
            links.append(link)
            return link
        }
    }

    var link: FakeNewChatLink { links.last! }

    /// Closes the sheet and opens it again on the page of `c1`, as the person does. The draft stays.
    func reopen(text: String = " Fix it ") async {
        model.close()
        model = ComputerNewChatModel(
            computers: model.computers, hasConsent: true, language: "he", timeZone: "Asia/Jerusalem",
            connect: { [services = world.services, make] in services.unlock.isOpen($0.id) ? make.links() : nil })
        model.text = text
        await model.start(on: "c1")
        link.emit(.connected)
        await link.reports.finish(0, .success(.full))
        await eventually("the report is here") { model.report != nil }
    }

    /// Opens the computer, and answers with the report.
    func open(_ report: ComputerNewChatReport = .full, on id: String = "c1") async {
        if model.computers.rows == nil { await model.computers.load() }
        await model.select(.computer(id))
        link.emit(.connected)
        await link.reports.finish(0, .success(report))
        await eventually("the report is here") { model.report == report }
    }

    /// Everything is ready for the start.
    func ready(_ report: ComputerNewChatReport = .full) async {
        await open(report)
        model.choose(folder: "f1")
        model.text = " Fix it "
    }

    /// Reads the report again and answers with another one.
    func update(_ change: (inout ComputerNewChatReport) -> Void) async {
        var report = model.report ?? .full
        change(&report)
        let number = link.reports.inputs.count
        link.stream.continuation.yield(.reportChanged)
        await link.reports.finish(number, .success(report))
        await eventually("the new report is here") { model.report == report }
    }
}
