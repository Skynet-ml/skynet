import PhosphorSwift
import SkynetCore
import SkynetUI
import SwiftUI

extension RunStatus {
    var icon: Ph {
        switch self {
        case .pending: .hourglass
        case .validating: .listChecks
        case .running: .playCircle
        case .success: .checkCircle
        case .failed: .xCircle
        case .cancelled: .prohibit
        case .paused: .pauseCircle
        case .stopped: .stopCircle
        case .unknown: .question
        }
    }
}

extension RunReason {
    var bannerKind: BannerKind {
        switch tone {
        case .info: .info
        case .warning: .warning
        case .error: .error
        }
    }
}

/// A row of buttons that selects one value. It scrolls, so that large text is never cut.
struct RunChoiceBar<Value: Hashable>: View {
    let label: String
    let values: [Value]
    let selection: Value
    let title: (Value) -> String
    let onSelect: (Value) -> Void

    var body: some View {
        ScrollView(.horizontal) {
            HStack(spacing: SpacingTokens.sm) {
                ForEach(values, id: \.self) { value in
                    SkynetButton(title(value), kind: value == selection ? .primary : .secondary) { onSelect(value) }
                        .accessibilityAddTraits(value == selection ? .isSelected : [])
                }
            }
            .padding(.horizontal, SpacingTokens.lg)
            .padding(.vertical, SpacingTokens.sm)
        }
        .scrollIndicators(.hidden)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(label)
    }
}

/// The messages above the content: old content, and a control that did not work.
struct RunMessages: View {
    let staleTextKey: String?
    let notice: RunControlNotice?
    let onRetry: () -> Void
    let onCloseNotice: () -> Void

    var body: some View {
        VStack(spacing: SpacingTokens.sm) {
            if let staleTextKey {
                SkynetBanner(
                    Localized.text(staleTextKey), kind: .warning,
                    actionTitle: Localized.text("mobile.common.retry"), action: onRetry)
            }
            if let notice {
                SkynetBanner(Localized.text(notice.problem.textKey), kind: .warning, onClose: onCloseNotice)
            }
        }
        // The view can appear together with its notice.
        .onChange(of: notice, initial: true) { _, notice in
            guard let notice else { return }
            AccessibilityNotification.Announcement(Localized.text(notice.problem.textKey)).post()
        }
    }
}

extension View {
    /// Asks before a control goes to the server. `onConfirm` gets the value that the dialog showed,
    /// because `item` can already be `nil` when it runs.
    func runControlDialog<Item: Sendable>(
        _ item: Item?,
        control: @escaping (Item) -> RunControl,
        onDismiss: @escaping @MainActor @Sendable () -> Void,
        onConfirm: @escaping (Item) -> Void
    ) -> some View {
        let isShown = item != nil
        let isPresented = Binding(get: { isShown }, set: { if !$0 { onDismiss() } })
        return confirmationDialog(
            Text(verbatim: item.map { Localized.text(control($0).questionKey) } ?? ""),
            isPresented: isPresented,
            titleVisibility: .visible,
            presenting: item
        ) { item in
            Button(role: control(item) == .cancel ? .destructive : nil) {
                onConfirm(item)
            } label: {
                Text(verbatim: Localized.text(control(item).titleKey))
            }
            Button(role: .cancel) {
            } label: {
                Text(verbatim: Localized.text("mobile.runs.confirm.back"))
            }
        } message: { item in
            Text(verbatim: Localized.text(control(item).explanationKey))
        }
        .closesForNewScreen(isPresented)
    }

    /// Tells a model each change of the phone's network while the screen is on top.
    func onNetworkChange(_ action: @escaping @MainActor (_ isOnline: Bool) -> Void) -> some View {
        task {
            for await isOnline in Connectivity.changes() { action(isOnline) }
        }
    }

    /// Runs `start` while the screen is on top and the app is open, and `stop` when one of them ends.
    func whileOnScreen(start: @escaping () -> Void, stop: @escaping () -> Void) -> some View {
        modifier(WhileOnScreen(start: start, stop: stop))
    }
}

private struct WhileOnScreen: ViewModifier {
    let start: () -> Void
    let stop: () -> Void
    // A list stays alive below the page that it opened, so the app's return alone must not start it.
    @State private var isVisible = false
    @Environment(\.scenePhase) private var scenePhase

    func body(content: Content) -> some View {
        content
            .onAppear {
                isVisible = true
                if scenePhase != .background { start() }
            }
            .onDisappear {
                isVisible = false
                stop()
            }
            .onChange(of: scenePhase) { _, phase in
                switch phase {
                case .active where isVisible: start()
                case .background: stop()
                default: break
                }
            }
    }
}
