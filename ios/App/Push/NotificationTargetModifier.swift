import SkynetCore
import SwiftUI

extension View {
    /// Marks this view as the screen of one chat or run. While it is on the screen, no banner shows for it,
    /// and its inbox items become read.
    func notificationTarget(_ target: PushTarget, in session: AppSession) -> some View {
        onAppear { session.push.appeared(target) }
            .onDisappear { session.push.disappeared(target) }
    }
}
