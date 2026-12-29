import Observation
import SkynetCore
#if canImport(SwiftUI)
import SwiftUI
#endif

/// The panels of a computer chat, in the order of the menu.
enum ComputerPanel: String, CaseIterable, Identifiable {
    case controls, changes, tasks, attachments, terminal, files, git

    var id: Self { self }

    var group: ComputerCommandGroup {
        switch self {
        case .controls: .controls
        case .changes: .changes
        case .tasks: .tasks
        case .attachments: .attachments
        case .terminal: .terminal
        case .files: .files
        case .git: .git
        }
    }
}

/// What a panel gets from its chat. It is the same value while the chat is open.
@MainActor
@Observable
final class ComputerPanelContext {
    let computer: SavedComputer
    let chatID: String
    /// Another one after the chat moved to a new connection, so read it for each command.
    fileprivate(set) var relay: any ComputerRelay
    let unlock: ComputerUnlock

    /// The title of the list, or the newer one of the computer.
    fileprivate(set) var title: String
    fileprivate(set) var connection = RelayState.connecting
    /// Nothing before the computer sends its limits.
    fileprivate(set) var policy: ComputerPolicy?
    /// Nothing before the chat is loaded.
    fileprivate(set) var status: ComputerChatStatus?
    fileprivate(set) var hasConsent: Bool
    /// The approved folder of the chat. Nothing before the chat is loaded, or when nobody knows it.
    var folderID: String? { status?.folderID }
    /// The way from the approved folder to the folder of the chat. Nothing for an older computer.
    var folderPath: String? { status?.folderPath }

    /// The requests that this phone answered and that the computer still shows as waiting. A panel
    /// that answers a request adds its id before it sends, and removes it when the answer failed.
    var answeredHere: Set<String> = []

    /// The attachments panel sets it. The composer sends the files with the next text.
    var draftFiles: (any ComputerDraftFiles)?

    @ObservationIgnored fileprivate var openPanel: (ComputerPanel, String?, String?) -> Void = { _, _, _ in }

    init(
        computer: SavedComputer, chatID: String, title: String = "", relay: any ComputerRelay,
        unlock: ComputerUnlock, hasConsent: Bool
    ) {
        self.computer = computer
        self.chatID = chatID
        self.title = title
        self.relay = relay
        self.unlock = unlock
        self.hasConsent = hasConsent
    }

    /// Opens another panel, for example a file from a diff. A panel that is off does not open.
    /// The item is in the folder of the chat when `folderID` is nothing.
    func open(_ panel: ComputerPanel, item: String? = nil, in folderID: String? = nil) {
        openPanel(panel, item, folderID)
    }
}

/// One panel of a chat. A later issue fills it: replace the one entry file in the folder of the
/// panel, and keep the name of the type. The entry lives while the chat is open and the computer
/// allows the panel.
@MainActor
protocol ComputerPanelEntry: AnyObject {
    init(context: ComputerPanelContext)

    /// The count on the button. Zero shows no count.
    var badge: Int { get }

    #if canImport(SwiftUI)
    /// The content of the panel. It is in a `NavigationStack`.
    var view: AnyView { get }

    /// A card in the chat above the requests, such as a plan that waits.
    var card: AnyView? { get }

    /// What the panel adds below the buttons of a request, such as "Allow for this session".
    func accessory(for approval: ComputerChatApproval) -> AnyView?
    #endif

    /// Runs after the connection, the limits, the consent, the mode, the folder, the title or the
    /// running turn changed, also when the panel is closed.
    func contextChanged()

    /// Runs after a tool or a task of the chat started or ended, also when the panel is closed.
    func workChanged()

    /// Shows one item, such as `src/main.py:12` in the files panel. The panel opens at the same time.
    /// With a `folderID` the path starts in that approved folder, else in the folder of the chat. The files panel
    /// gets an item only when the phone knows that folder.
    func show(_ item: String, in folderID: String?)
}

extension ComputerPanelEntry {
    var badge: Int { 0 }
    #if canImport(SwiftUI)
    var view: AnyView { AnyView(ComputerEmptyPanel()) }
    var card: AnyView? { nil }
    func accessory(for approval: ComputerChatApproval) -> AnyView? { nil }
    #endif
    func contextChanged() {}
    func workChanged() {}
    func show(_ item: String, in folderID: String?) {}
}

/// Reads a list again while the chat works. One read runs at a time, and all work that comes during a
/// read or its pause gets one more read.
@MainActor
final class ComputerWorkReader {
    private let pause: Duration
    private let read: @MainActor () async -> Void
    private var isOld = false
    private var isReading = false

    init(pause: Duration = .seconds(1), read: @escaping @MainActor () async -> Void) {
        self.pause = pause
        self.read = read
    }

    func readAgain() {
        isOld = true
        guard !isReading else { return }
        isReading = true
        Task {
            while isOld {
                isOld = false
                await read()
                try? await Task.sleep(for: pause)
            }
            isReading = false
        }
    }
}

/// The panels that the computer supports and allows now.
@MainActor
@Observable
final class ComputerPanels {
    typealias Make = @MainActor (ComputerPanel, ComputerPanelContext) -> any ComputerPanelEntry

    let context: ComputerPanelContext
    /// The panel on the screen.
    var current: ComputerPanel?
    private var entries: [ComputerPanel: any ComputerPanelEntry] = [:]

    @ObservationIgnored private let make: Make

    init(context: ComputerPanelContext, make: @escaping Make = ComputerPanels.entry) {
        self.context = context
        self.make = make
        context.openPanel = { [weak self] in self?.open($0, item: $1, in: $2) }
    }

    var visible: [ComputerPanel] { ComputerPanel.allCases.filter { entries[$0] != nil } }

    /// Where a path in an answer starts, below the approved folder. Nothing when no path can open, because the
    /// files panel is off or the phone does not know the folder of the chat.
    var answerFolder: String? {
        entries[.files] != nil && isApproved(context.folderID) ? context.folderPath : nil
    }

    /// The count of all panels, for the button.
    var badge: Int { entries.values.reduce(0) { $0 + $1.badge } }

    func entry(_ panel: ComputerPanel) -> (any ComputerPanelEntry)? { entries[panel] }

    func open(_ panel: ComputerPanel, item: String? = nil, in folderID: String? = nil) {
        guard let entry = entries[panel] else { return }
        // The same path can be in another folder, so a file whose folder nobody knows does not open.
        let isKnown = folderID.map(isApproved) ?? (answerFolder != nil)
        if let item, panel != .files || isKnown { entry.show(item, in: folderID) }
        current = panel
    }

    private func isApproved(_ folderID: String?) -> Bool {
        context.policy?.folders.contains { $0.id == folderID } == true
    }

    func update(connection: RelayState) {
        guard connection != context.connection else { return }
        context.connection = connection
        changed()
    }

    /// The chat goes on over a new connection. The files of the draft stay. The other panels show
    /// content of the ended connection, so the new limits make them again.
    func move(to relay: any ComputerRelay) {
        context.relay = relay
        entries = entries.filter { $0.key == .attachments }
        current = nil
        context.policy = nil
    }

    func update(hasConsent: Bool) {
        guard hasConsent != context.hasConsent else { return }
        context.hasConsent = hasConsent
        changed()
    }

    func update(status: ComputerChatStatus?) {
        let old = context.status
        guard status != old else { return }
        context.status = status
        let hasNewTitle = status?.title.map { $0 != context.title } == true
        if hasNewTitle, let title = status?.title { context.title = title }
        // The queue and the requests change often, and no closed panel needs them.
        if status?.turnID != old?.turnID || status?.mode != old?.mode || status?.settings != old?.settings
            || status?.folderID != old?.folderID || status?.folderPath != old?.folderPath
            || hasNewTitle
        {
            changed()
        } else if status?.workChanges != old?.workChanges {
            for entry in entries.values { entry.workChanged() }
        }
    }

    func update(policy: ComputerPolicy?) {
        guard policy != context.policy else { return }
        context.policy = policy
        for panel in ComputerPanel.allCases {
            let isOn = policy.map {
                $0.supportedGroups.contains(panel.group) && $0.allowedGroups.contains(panel.group)
            }
            if isOn == true {
                if entries[panel] == nil { entries[panel] = make(panel, context) }
            } else {
                // The computer took the permission back, so the phone keeps no content of the panel.
                entries[panel] = nil
                if panel == .attachments { context.draftFiles = nil }
                if current == panel { current = nil }
            }
        }
        changed()
    }

    private func changed() {
        for entry in entries.values { entry.contextChanged() }
    }

    static func entry(_ panel: ComputerPanel, _ context: ComputerPanelContext) -> any ComputerPanelEntry {
        switch panel {
        case .controls: ComputerControlsEntry(context: context)
        case .changes: ComputerChangesEntry(context: context)
        case .tasks: ComputerTasksEntry(context: context)
        case .attachments: ComputerAttachmentsEntry(context: context)
        case .terminal: ComputerTerminalEntry(context: context)
        case .files: ComputerFilesEntry(context: context)
        case .git: ComputerGitEntry(context: context)
        }
    }
}
