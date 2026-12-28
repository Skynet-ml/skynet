import Observation
import SkynetCore

/// The inbox of one sign-in, for the views. The app makes a new one for each sign-in.
@MainActor @Observable final class InboxModel {
    private(set) var snapshot = InboxSnapshot.initial
    private(set) var clearFailed = false
    @ObservationIgnored private let inbox: Inbox

    init(inbox: Inbox) {
        self.inbox = inbox
        // Not a `.task` of a view: a cancel ends the stream, and a view goes away with each tab change.
        // `Inbox.close` ends this one.
        Task { [weak self, updates = inbox.updates] in
            for await snapshot in updates { self?.snapshot = snapshot }
        }
    }

    func refresh() async {
        await inbox.refresh()
    }

    /// The screen of this target is open.
    func opened(_ target: PushTarget) async {
        await inbox.opened(target)
    }

    /// The session ended.
    func close() async {
        await inbox.close()
    }

    func retry() async {
        await inbox.retry()
    }

    func loadMore(automatic: Bool = false) {
        Task { await inbox.loadMore(automatic: automatic) }
    }

    /// Marks the item as read and returns the screen to open. The screen does not wait for the server.
    func open(_ item: NotificationItem) -> PushTarget {
        Task { _ = await inbox.open(item) }
        return item.target
    }

    func clear() async {
        clearFailed = false
        do {
            try await inbox.clear()
        } catch {
            clearFailed = true
        }
    }

    func closeClearError() {
        clearFailed = false
    }
}
