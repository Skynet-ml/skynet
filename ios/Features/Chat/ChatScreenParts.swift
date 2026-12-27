import PhosphorSwift
import SkynetCore
import SkynetUI
import SwiftUI

/// The messages above the content: old content, and a change that did not work.
struct ChatMessages: View {
    let staleTextKey: String?
    var noticeKey: String?
    let onRetry: () -> Void
    var onCloseNotice: () -> Void = {}

    var body: some View {
        VStack(spacing: SpacingTokens.sm) {
            if let staleTextKey {
                SkynetBanner(
                    Localized.text(staleTextKey), kind: .warning,
                    actionTitle: Localized.text("mobile.common.retry"), action: onRetry)
            }
            if let noticeKey {
                SkynetBanner(Localized.text(noticeKey), kind: .warning, onClose: onCloseNotice)
            }
        }
        .onChange(of: noticeKey, initial: true) { _, key in
            guard let key else { return }
            AccessibilityNotification.Announcement(Localized.text(key)).post()
        }
    }
}

extension View {
    /// Runs `start` while the screen is on top and the app is open, and `stop` when one of them ends.
    func chatWhileOnScreen(start: @escaping () -> Void, stop: @escaping () -> Void) -> some View {
        modifier(ChatWhileOnScreen(start: start, stop: stop))
    }

    /// Tells a model each change of the phone's network while the screen is on top.
    func onChatNetworkChange(_ action: @escaping @MainActor (_ isOnline: Bool) -> Void) -> some View {
        task {
            for await isOnline in Connectivity.changes() { action(isOnline) }
        }
    }

    /// The look of each row in a chat list.
    func chatListRow(insets: EdgeInsets) -> some View {
        listRowInsets(insets)
            .listRowSeparator(.hidden)
            .listRowBackground(ColorTokens.background.color)
    }
}

private struct ChatWhileOnScreen: ViewModifier {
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
