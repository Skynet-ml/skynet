import SkynetCore
import SwiftUI

extension View {
    /// Marks this view as the screen of one chat or run. While it is on the screen, no banner shows for it,
    /// and its inbox items become read.
    ///
    /// - Parameter target: Nil for a new chat, until the server gives it an id.
    func notificationTarget(_ target: PushTarget?, in session: AppSession) -> some View {
        modifier(NotificationTargetModifier(target: target, push: session.push))
    }
}

private struct NotificationTargetModifier: ViewModifier {
    let target: PushTarget?
    let push: PushCenter
    /// A new chat can get its id while another tab is open.
    @State private var isVisible = false

    func body(content: Content) -> some View {
        // The container stays when the view changes from its loading state to its content.
        VStack(spacing: 0) { content }
            .onAppear {
                isVisible = true
                push.screenChanged(from: nil, to: target)
            }
            .onDisappear {
                isVisible = false
                push.screenChanged(from: target, to: nil)
            }
            .onChange(of: target) { old, new in
                if isVisible { push.screenChanged(from: old, to: new) }
            }
    }
}
