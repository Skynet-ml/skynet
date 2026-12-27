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
    let computer: PairedComputer
    let chatID: String
    let relay: any ComputerRelay
    let unlock: ComputerUnlock

    fileprivate(set) var connection = RelayState.connecting
    /// Nothing before the computer sends its limits.
    fileprivate(set) var policy: ComputerPolicy?
    /// Nothing before the chat is loaded.
    fileprivate(set) var status: ComputerChatStatus?
    fileprivate(set) var hasConsent: Bool

    /// The requests that this phone answered and that the computer still shows as waiting. A panel
    /// that answers a request adds its id before it sends, and removes it when the answer failed.
    var answeredHere: Set<String> = []

    /// The attachments panel sets it. The composer sends the files with the next text.
    var draftFiles: (any ComputerDraftFiles)?

    @ObservationIgnored fileprivate var openPanel: (ComputerPanel, String?) -> Void = { _, _ in }

    init(computer: PairedComputer, chatID: String, relay: any ComputerRelay, unlock: ComputerUnlock, hasConsent: Bool) {
        self.computer = computer
        self.chatID = chatID
        self.relay = relay
        self.unlock = unlock
        self.hasConsent = hasConsent
    }

    /// Opens another panel, for example a file from a diff. A panel that is off does not open.
    func open(_ panel: ComputerPanel, item: String? = nil) {
        openPanel(panel, item)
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

    /// Runs after the connection, the limits, the consent, the mode or the running turn changed,
    /// also when the panel is closed.
    func contextChanged()

    /// Shows one item, such as `src/main.py:12` in the files panel. The panel opens at the same time.
    func show(_ item: String)
}

extension ComputerPanelEntry {
    var badge: Int { 0 }
    #if canImport(SwiftUI)
    var view: AnyView { AnyView(ComputerEmptyPanel()) }
    var card: AnyView? { nil }
    func accessory(for approval: ComputerChatApproval) -> AnyView? { nil }
    #endif
    func contextChanged() {}
    func show(_ item: String) {}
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
        context.openPanel = { [weak self] in self?.open($0, item: $1) }
    }

    var visible: [ComputerPanel] { ComputerPanel.allCases.filter { entries[$0] != nil } }

    /// The count of all panels, for the button.
    var badge: Int { entries.values.reduce(0) { $0 + $1.badge } }

    func entry(_ panel: ComputerPanel) -> (any ComputerPanelEntry)? { entries[panel] }

    func open(_ panel: ComputerPanel, item: String? = nil) {
        guard let entry = entries[panel] else { return }
        if let item { entry.show(item) }
        current = panel
    }

    func update(connection: RelayState) {
        guard connection != context.connection else { return }
        context.connection = connection
        changed()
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
        // The queue and the requests change often, and no closed panel needs them.
        if status?.turnID != old?.turnID || status?.mode != old?.mode { changed() }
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
