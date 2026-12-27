import Observation
import SkynetCore

/// Lets SwiftUI follow a `ChatListModel`.
@MainActor @Observable
final class ChatListStore {
    private(set) var state: ChatListModel.State
    @ObservationIgnored let model: ChatListModel

    init(_ model: ChatListModel) {
        self.model = model
        state = model.state
        model.onChange = { [weak self] in self?.state = $0 }
    }
}

/// Lets SwiftUI follow a `ChatModel`.
///
/// Each part changes alone. While an answer streams, only `turn` changes, so SwiftUI does not look at the
/// rows before it.
@MainActor @Observable
final class ChatStore {
    /// The step whose sheet is open.
    struct Detail {
        let title: String
        /// What the row showed at the tap. The live row can go when the stored chat replaces it.
        let item: ChatFeedItem
    }

    /// All but the rows: `earlierRows` and `turnRows` are empty here.
    private(set) var page: ChatModel.State
    private(set) var earlier: [ChatFeedItem] = []
    private(set) var turn: [ChatFeedItem] = []
    /// Counts the changes of the rows.
    private(set) var changes = 0
    private(set) var olderAnchor: String?
    private(set) var isEmpty = true
    var showsDetail = false
    private(set) var detail: Detail?

    @ObservationIgnored let model: ChatModel
    /// Sends the newest message again. Nil until the composer sets it; the row of a failed turn then has no button.
    @ObservationIgnored var onSendAgain: (() -> Void)?
    @ObservationIgnored private var feed = ChatFeed()
    @ObservationIgnored private var end = ChatEndTracker()

    init(_ model: ChatModel) {
        self.model = model
        page = model.state
        show(model.state)
        model.onChange = { [weak self] in self?.show($0) }
    }

    /// Whether the feed must follow its end.
    var isAtEnd: Bool { end.isAtEnd }

    /// True when the list must go to its end again.
    func scrolled(to place: ChatEndTracker.Place) -> Bool {
        let mustShowEnd = end.move(place)
        model.setAtEnd(end.isAtEnd)
        return mustShowEnd
    }

    func showEnd() {
        end.showEnd()
        model.setAtEnd(true)
    }

    func toggle(_ id: String) {
        feed.toggle(id)
        takeRows()
    }

    func openDetail(_ item: ChatFeedItem, title: String) {
        detail = Detail(title: title, item: item)
        showsDetail = true
    }

    /// The newest state of the open step.
    var detailItem: ChatFeedItem? {
        guard let detail else { return nil }
        return (turn.first { $0.id == detail.item.id } ?? earlier.first { $0.id == detail.item.id }) ?? detail.item
    }

    private func show(_ state: ChatModel.State) {
        let page = state.withoutRows
        if page != self.page { self.page = page }
        feed.update(state)
        takeRows()
    }

    private func takeRows() {
        let before = changes
        if feed.earlier != earlier { (earlier, changes) = (feed.earlier, before + 1) }
        if feed.turn != turn { (turn, changes) = (feed.turn, before + 1) }
        if isEmpty != (earlier.isEmpty && turn.isEmpty) { isEmpty.toggle() }
        if feed.olderAnchor != olderAnchor { olderAnchor = feed.olderAnchor }
    }
}
