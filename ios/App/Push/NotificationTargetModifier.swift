import SkynetCore
import SwiftUI

extension View {
    /// Marks this view as the screen of one chat or run. While it is on the screen, no banner shows for it,
    /// and its inbox items become read.
    func notificationTarget(_ target: PushTarget, in session: AppSession) -> some View {
        // The container stays when the view changes from its loading state to its content.
        VStack(spacing: 0) { self }
            .onAppear { session.push.appeared(target) }
            .onDisappear { session.push.disappeared(target) }
    }
}
