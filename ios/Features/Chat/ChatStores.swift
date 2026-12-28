import Foundation
import Observation
import SkynetCore
import SkynetUI

// Neither package knows the other one. ChatContentTests of SkynetUI checks this pair.
extension MarkdownDocument: @retroactive ChatMarkdownDocument {}
extension MarkdownDocument.Section: @retroactive ChatMarkdownSection {}

/// One row of the transcript, with a Markdown block of SkynetUI.
typealias ChatItem = ChatFeedItem<MarkdownBlock>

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
        let item: ChatItem
    }

    /// All but the rows: `earlierRows` and `turnRows` are empty here.
    private(set) var page: ChatModel.State
    private(set) var earlier: [ChatItem] = []
    private(set) var turn: [ChatItem] = []
    /// Counts the changes of the rows.
    private(set) var changes = 0
    /// Where the list must stay after older messages came.
    private(set) var olderAnchor: ChatPlaceAnchor?
    /// The first rows report their place, because older messages come above them. The other rows report nothing.
    private(set) var placedIDs: [String] = []
    private(set) var isEmpty = true
    var showsDetail = false
    private(set) var detail: Detail?
    /// The answer that the person reports.
    var reportTarget: ContentReportTarget?
    /// The id of the answer to report by mail. Only a chat on a computer uses it.
    var mailReport: String?
    /// The chat is on a computer, so the server knows neither its answers nor its turns.
    let isMirror: Bool
    /// Opens a file that an answer names, such as `src/main.py:12`. Nil when the chat has no files to open.
    var onOpenFile: ((String) -> Void)?
    /// Where the path of such a file starts, below the approved folder of the computer.
    var answerFolder = ""

    @ObservationIgnored let model: ChatModel
    /// Sends the newest message again. Nil until the composer sets it; the row of a failed turn then has no button.
    @ObservationIgnored var onSendAgain: (() -> Void)?
    @ObservationIgnored private var feed = ChatFeed<MarkdownDocument>()
    @ObservationIgnored private var end = ChatEndTracker()
    /// The newest places on the screen. No view reads them, so a scroll updates no view.
    @ObservationIgnored private var places: [String: CGRect] = [:]
    @ObservationIgnored var listFrame = CGRect.zero
    @ObservationIgnored private var olderRowID: String?

    private static let placedRows = 10

    init(_ model: ChatModel, isMirror: Bool = false) {
        self.model = model
        self.isMirror = isMirror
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

    func placed(_ id: String, at frame: CGRect?) { places[id] = frame }

    func toggle(_ id: String) {
        feed.toggle(id)
        takeRows()
    }

    func openDetail(_ item: ChatItem, title: String) {
        detail = Detail(title: title, item: item)
        showsDetail = true
    }

    /// The newest state of the open step.
    var detailItem: ChatItem? {
        guard let detail else { return nil }
        return (turn.first { $0.id == detail.item.id } ?? earlier.first { $0.id == detail.item.id }) ?? detail.item
    }

    private func show(_ state: ChatModel.State) {
        let page = state.withoutRows
        if page != self.page { self.page = page }
        feed.update(state)
        if feed.olderAnchor != olderRowID {
            olderRowID = feed.olderAnchor
            olderAnchor = olderRowID.map { placeAnchor(orTopOf: $0) }
        }
        takeRows()
    }

    /// The rows did not change yet, so the places are the ones that the person sees.
    private func placeAnchor(orTopOf id: String) -> ChatPlaceAnchor {
        let rows = placedIDs.compactMap { id in
            places[id].map {
                ChatPlaceAnchor.Row(id: id, top: $0.minY - listFrame.minY, height: $0.height)
            }
        }
        return ChatPlaceAnchor(rows: rows, screen: listFrame.height) ?? ChatPlaceAnchor(id: id, y: 0)
    }

    private func takeRows() {
        let before = changes
        if feed.earlier != earlier { (earlier, changes) = (feed.earlier, before + 1) }
        if feed.turn != turn { (turn, changes) = (feed.turn, before + 1) }
        if isEmpty != (earlier.isEmpty && turn.isEmpty) { isEmpty.toggle() }
        let first = (earlier.prefix(Self.placedRows) + turn.prefix(max(0, Self.placedRows - earlier.count))).map(\.id)
        if first != placedIDs {
            placedIDs = first
            places = places.filter { first.contains($0.key) }
        }
    }
}
