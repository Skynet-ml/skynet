/// A Markdown text that can grow. The blocks are the same for each way to cut the text.
///
/// The document cuts the text at the lines where a new top-level block starts. Only the text after the
/// last cut parses again. A segment has a size limit, so the cost of an append does not
/// grow with the message, and no input makes the parser slow.
///
/// Differences from CommonMark, on purpose:
/// - `[label]: url` stays text and defines nothing. Otherwise the end of a message changes its start.
/// - HTML shows as text.
public struct MarkdownDocument: Sendable {
    /// Some blocks one after the other. An append changes only the last sections,
    /// so a view can skip the others, and a copy of the document stays cheap.
    public struct Section: Identifiable, Equatable, Sendable {
        static let size = 32

        public let id: Int
        public fileprivate(set) var blocks: [MarkdownBlock]
    }

    public private(set) var sections: [Section] = []
    public var blocks: [MarkdownBlock] { sections.flatMap(\.blocks) }

    /// The blocks before this one do not change again.
    private var settledCount = 0
    private var state: State
    /// The last line, without its end.
    private var line: [UInt8] = []
    private var offset = 0
    private var skipsLineFeed = false
    private let limits: MarkdownLimits

    static let mostTableColumns = 64
    static let mostNesting = 32

    public init() {
        self.init(limits: MarkdownLimits())
    }

    init(limits: MarkdownLimits) {
        self.limits = limits
        state = State(limits: limits)
    }

    /// A text that does not grow.
    public init(_ text: String) {
        self.init(text, limits: MarkdownLimits())
    }

    init(_ text: String, limits: MarkdownLimits) {
        self.init(limits: limits)
        read(text)
        finish()
    }

    public mutating func append(_ text: String) {
        guard !text.isEmpty else { return }
        read(text)
        showTail(isStreaming: true)
    }

    /// Shows the end of the text as written, with no guess about what comes next.
    public mutating func finish() {
        showTail(isStreaming: false)
    }

    private mutating func read(_ text: String) {
        removeOpenBlocks()
        var closed: [MarkdownBlock] = []
        var text = text
        text.withUTF8 { bytes in
            var index = 0
            while index < bytes.count {
                let byte = bytes[index]
                if skipsLineFeed {
                    skipsLineFeed = false
                    if byte == UInt8(ascii: "\n") {
                        index += 1
                        offset += 1
                        continue
                    }
                }
                if byte == UInt8(ascii: "\n") || byte == UInt8(ascii: "\r") {
                    skipsLineFeed = byte == UInt8(ascii: "\r")
                    index += 1
                    endLine(hasLineEnd: true, closed: &closed)
                    continue
                }
                // The cut must not be inside a UTF-8 character.
                if line.count >= limits.lineBytes, byte & 0xC0 != 0x80 {
                    endLine(hasLineEnd: false, closed: &closed)
                }
                var end = index + 1
                while end < bytes.count, bytes[end] != UInt8(ascii: "\n"), bytes[end] != UInt8(ascii: "\r"),
                      line.count + end - index < limits.lineBytes { end += 1 }
                line.append(contentsOf: bytes[index..<end])
                index = end
            }
        }
        add(closed)
        settledCount += closed.count
    }

    private mutating func endLine(hasLineEnd: Bool, closed: inout [MarkdownBlock]) {
        state.add(line[...], at: offset, hasLineEnd: hasLineEnd, closed: &closed)
        offset += line.count + (hasLineEnd ? 1 : 0)
        line.removeAll(keepingCapacity: true)
    }

    private mutating func showTail(isStreaming: Bool) {
        removeOpenBlocks()
        var open: [MarkdownBlock] = []
        var tail = state
        if !line.isEmpty, !(isStreaming && state.hides(line)) {
            tail.add(line[...], at: offset, hasLineEnd: false, closed: &open)
        }
        tail.segment?.appendBlocks(to: &open, isStreaming: isStreaming)
        add(open)
    }

    private mutating func add(_ blocks: [MarkdownBlock]) {
        for block in blocks {
            if sections.last.map({ $0.blocks.count == Section.size }) ?? true {
                sections.append(Section(id: sections.count, blocks: []))
            }
            sections[sections.count - 1].blocks.append(block)
        }
    }

    private mutating func removeOpenBlocks() {
        let full = settledCount / Section.size
        let rest = settledCount % Section.size
        sections.removeSubrange(min(full + (rest > 0 ? 1 : 0), sections.count)...)
        if rest > 0 { sections[full].blocks.removeSubrange(rest...) }
    }
}

/// The open segment and what the next one needs from those before it.
private struct State: Sendable {
    struct ListEnd {
        let delimiter: UInt8
        let number: Int
    }

    let limits: MarkdownLimits
    var segment: MarkdownSegment?
    /// Set while the last segment is an item of an ordered list.
    private var list: ListEnd?

    init(limits: MarkdownLimits) {
        self.limits = limits
    }

    mutating func add(_ bytes: ArraySlice<UInt8>, at offset: Int, hasLineEnd: Bool, closed: inout [MarkdownBlock]) {
        let line = MarkdownLine(bytes)
        switch segment?.add(line, hasLineEnd: hasLineEnd) {
        case .open:
            return
        case .ended:
            close(&closed)
            return
        case .startsNext:
            close(&closed)
        case .needsCut(let place):
            guard let (rest, continuation) = segment?.cut(place) else {
                segment?.appendLine(line, hasLineEnd: hasLineEnd)
                return
            }
            var start = segment.map { $0.start + $0.size } ?? offset
            close(&closed)
            let endsItem = line.isBlank && continuation.endsInEmptyItem
            goOn(continuation, endsItem: endsItem, isInLine: place == .inLine, at: place == .inLine ? offset : start)
            if place == .inLine {
                segment?.appendRest(bytes, hasLineEnd: hasLineEnd)
                return
            }
            for line in rest.split(separator: UInt8(ascii: "\n"), omittingEmptySubsequences: false).dropLast() {
                add(line, at: start, hasLineEnd: true, closed: &closed)
                start += line.count + 1
            }
            add(bytes, at: offset, hasLineEnd: hasLineEnd, closed: &closed)
            return
        case nil:
            break
        }
        if !line.isBlank { open(line, at: offset, hasLineEnd: hasLineEnd) }
    }

    private mutating func close(_ closed: inout [MarkdownBlock]) {
        let count = closed.count
        segment?.appendBlocks(to: &closed, isStreaming: false)
        segment = nil
        // Another block after the item ends its list.
        if closed.count > count, case .listItem? = closed.last?.content { return }
        if closed.count > count { list = nil }
    }

    private mutating func goOn(
        _ continuation: MarkdownContinuation, endsItem: Bool, isInLine: Bool, at offset: Int
    ) {
        list = nil
        if case .item(_, let delimiter, let number?)? = continuation.containers.first {
            list = ListEnd(delimiter: delimiter, number: number)
        }
        var continuation = continuation
        if endsItem { continuation.containers.removeLast() }
        guard isInLine || !continuation.isEmpty else { return }
        segment = MarkdownSegment(continuation, isInLine: isInLine, at: offset, limits: limits)
    }

    private mutating func open(_ line: MarkdownLine, at offset: Int, hasLineEnd: Bool) {
        var next = MarkdownSegment(line, at: offset, hasLineEnd: hasLineEnd, limits: limits)
        if case .listItem(let marker) = next.kind, let number = marker.number {
            // CommonMark counts from the first number of the list.
            if let list, list.delimiter == marker.delimiter { next.number = list.number + 1 }
            list = ListEnd(delimiter: marker.delimiter, number: next.number ?? number)
        } else {
            list = nil
        }
        segment = next
    }

    func hides(_ bytes: [UInt8]) -> Bool {
        let line = MarkdownLine(bytes[...])
        return segment?.hides(line) ?? line.isOnlyMarkers
    }
}
