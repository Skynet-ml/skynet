import Foundation
import Observation

/// The files panel of a computer chat: the tree of one approved folder, the search, and one open file.
///
/// It keeps everything in memory only. When the computer takes the permission back, it drops everything.
@MainActor
@Observable
final class ComputerFilesModel {
    struct Row: Identifiable, Equatable {
        enum Kind: Equatable {
            case folder(isOpen: Bool)
            case file
            /// The folder at `path` has no files that the phone can see.
            case empty
            case loading
            /// The folder at `path` has another page.
            case more
            case failed(ComputerFileFailure)
        }

        let path: String
        let name: String
        let depth: Int
        let kind: Kind

        var id: String {
            switch kind {
            case .folder, .file: path
            // No file name has a NUL.
            case .empty, .loading, .more, .failed: path + "\0"
            }
        }
    }

    enum Search: Equatable {
        case none
        case searching
        case found(ComputerFileMatches)
        case failed(ComputerFileFailure)
    }

    struct OpenFile: Equatable {
        enum Phase: Equatable {
            case loading
            case ready(ComputerFileContent)
            case failed(ComputerFileFailure)
        }

        let path: String
        /// The line that a chat or a diff named.
        let line: Int?
        fileprivate(set) var phase: Phase = .loading
        /// The size on the computer.
        fileprivate(set) var size = 0
        /// False shows a Markdown file as its source.
        fileprivate(set) var showsMarkdown: Bool

        /// The text to copy: all lines that the phone has. Each line ends in the same way.
        var text: String? {
            guard case .ready(.text(let lines, _)) = phase, !lines.isEmpty else { return nil }
            return lines.joined(separator: "\n")
        }

        var name: String { path.split(separator: "/").last.map(String.init) ?? path }

        var isMarkdown: Bool {
            ["md", "markdown"].contains((path as NSString).pathExtension.lowercased())
        }

        /// The line to show, when the phone has it.
        var shownLine: Int? {
            guard let line, case .ready(.text(let lines, _)) = phase, line <= lines.count else { return nil }
            return line
        }

        var isLineMissing: Bool {
            guard line != nil, case .ready(.text) = phase else { return false }
            return shownLine == nil
        }
    }

    private struct Listing {
        let request = UUID()
        var entries: [ComputerFileEntry] = []
        var next: String?
        var isLoading = true
        var failure: ComputerFileFailure?
    }

    /// The approved folders. Empty while files are off on the computer.
    private(set) var folders: [ComputerFileFolder] = []
    private(set) var folder: ComputerFileFolder?
    /// The computer took back the permission while the panel was in use.
    private(set) var wasTurnedOff = false
    private(set) var search: Search = .none
    private(set) var file: OpenFile?

    private var listings: [String: Listing] = [:]
    private var openFolders: Set<String> = []
    /// The person, a chat or a diff named the folder.
    @ObservationIgnored private var isFolderNamed = false

    @ObservationIgnored private let computer: any ComputerFileReading
    /// An answer of an earlier search or file does not count.
    @ObservationIgnored private var searchRequest = UUID()
    @ObservationIgnored private var fileRequest = UUID()

    init(computer: any ComputerFileReading) {
        self.computer = computer
    }

    /// The tree as a flat list, for a lazy list on the screen.
    var rows: [Row] { rows(in: "", depth: 0) }

    // MARK: - Folders

    /// Call it with the limits that the computer sends, at the start and after each change. It reads nothing,
    /// because a closed panel must not ask for Face ID.
    ///
    /// The panel starts in the approved folder of the chat, open down to the folder that the chat works in. That
    /// folder can come after the limits, and it then replaces the first folder only while nobody used the panel.
    func update(folders: [ComputerFileFolder], chatFolderID: String? = nil, chatFolderPath: String? = nil) {
        // The text that the files are off stays until the person chooses another folder.
        let canStart = !wasTurnedOff || self.folders.isEmpty
        self.folders = folders
        let chatFolder = folders.first { $0.id == chatFolderID }
        if let folder {
            if let chatFolder, !isFolderNamed, needsTree, search == .none {
                select(chatFolder, openTo: chatFolderPath)
            } else if let present = folders.first(where: { $0.id == folder.id }) {
                self.folder = present
            } else {
                turnOff()
            }
        } else if canStart, let start = chatFolder ?? folders.first {
            select(start, openTo: start == chatFolder ? chatFolderPath : nil)
        }
    }

    func choose(_ folder: ComputerFileFolder) async {
        guard folders.contains(folder) else { return }
        select(folder)
        isFolderNamed = true
        await start()
    }

    /// The tree is on the screen and has no content yet. A file on top of it loads first, so that
    /// Face ID asks one time.
    var needsTree: Bool { folder != nil && file == nil && listings[""] == nil }

    func start() async {
        if needsTree { await loadTree() }
    }

    /// Why the whole panel is closed.
    var lock: UnlockFailure? {
        if case .locked(let reason) = listings[""]?.failure { reason } else { nil }
    }

    private func select(_ folder: ComputerFileFolder, openTo path: String? = nil) {
        clear()
        let names = (path ?? "").split(separator: "/")
        openFolders = Set(names.indices.map { names[...$0].joined(separator: "/") })
        self.folder = folder
        isFolderNamed = false
        wasTurnedOff = false
    }

    // MARK: - Tree

    func toggle(_ path: String) async {
        if openFolders.remove(path) != nil { return }
        openFolders.insert(path)
        if listings[path] == nil || listings[path]?.failure != nil { await load(path) }
    }

    /// Loads the next page of a folder, or tries again after an error.
    func loadMore(_ path: String) async {
        guard let listing = listings[path], !listing.isLoading else { return }
        await load(path, after: listing)
    }

    /// Loads the first page of each open folder again.
    func refresh() async {
        guard folder != nil else { return }
        listings = [:]
        await loadTree()
    }

    /// Loads the first page of the top folder and of each open folder. Each read of a closed key asks for Face ID,
    /// so it asks for nothing more after the first answer that is no.
    private func loadTree() async {
        await load("")
        var paths = openFolders.sorted()[...]
        while lock == nil, let path = paths.popFirst() {
            // The person can close or open a folder in the meantime.
            guard openFolders.contains(path), listings[path] == nil else { continue }
            await load(path)
            guard let failure = listings[path]?.failure, case .locked = failure else { continue }
            // Each other folder says why it is empty, and the person can open it.
            for path in paths where openFolders.contains(path) {
                listings[path] = Listing(isLoading: false, failure: failure)
            }
            return
        }
    }

    private func load(_ path: String, after last: Listing? = nil) async {
        guard let folder else { return }
        var listing = Listing()
        listing.entries = last?.entries ?? []
        listing.next = last?.next
        listings[path] = listing
        let request = listing.request
        do {
            let page = try await computer.list(folder.id, path: path, after: listing.next)
            guard listings[path]?.request == request else { return }
            let known = Set(listing.entries.map(\.name))
            listing.entries += page.entries.filter { !known.contains($0.name) }
            listing.next = page.next
        } catch {
            guard listings[path]?.request == request, !isTurnedOff(error) else { return }
            listing.failure = ComputerFileFailure(error)
        }
        listing.isLoading = false
        listings[path] = listing
    }

    private func rows(in path: String, depth: Int) -> [Row] {
        guard let listing = listings[path] else { return [] }
        var rows: [Row] = []
        for entry in listing.entries {
            let child = path.isEmpty ? entry.name : "\(path)/\(entry.name)"
            let isOpen = openFolders.contains(child)
            rows.append(Row(
                path: child, name: entry.name, depth: depth, kind: entry.isFolder ? .folder(isOpen: isOpen) : .file))
            if entry.isFolder, isOpen { rows += self.rows(in: child, depth: depth + 1) }
        }
        let end: Row.Kind? =
            if listing.isLoading { .loading }
            else if let failure = listing.failure { .failed(failure) }
            else if listing.next != nil { .more }
            else if listing.entries.isEmpty { .empty }
            else { nil }
        if let end { rows.append(Row(path: path, name: "", depth: depth, kind: end)) }
        return rows
    }

    // MARK: - Search

    /// An empty text shows the tree again.
    func find(_ text: String) async {
        let query = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let request = UUID()
        searchRequest = request
        guard let folder, !query.isEmpty else {
            search = .none
            return
        }
        search = .searching
        do {
            let matches = try await computer.search(folder.id, query: query)
            if searchRequest == request { search = .found(matches) }
        } catch {
            guard searchRequest == request, !isTurnedOff(error) else { return }
            search = .failed(ComputerFileFailure(error))
        }
    }

    // MARK: - File

    /// Opens a file of the present folder, or of the folder that a chat or a diff names. They give
    /// the line too.
    func open(_ path: String, line: Int? = nil, in folderID: String? = nil) async {
        if let folderID, folder?.id != folderID {
            guard let named = folders.first(where: { $0.id == folderID }) else { return }
            select(named)
        }
        if folderID != nil { isFolderNamed = true }
        guard let folder else { return }
        let request = UUID()
        fileRequest = request
        var opened = OpenFile(path: path, line: line, showsMarkdown: line == nil)
        file = opened
        do {
            let (content, size) = try await read(path, in: folder, request: request)
            opened.size = size
            opened.phase = .ready(content)
        } catch {
            guard fileRequest == request, !isTurnedOff(error) else { return }
            opened.phase = .failed(ComputerFileFailure(error))
        }
        // The person closed the file, or opened another one.
        if fileRequest == request, file != nil { file = opened }
    }

    func tryFileAgain() async {
        guard let file else { return }
        await open(file.path, line: file.line)
    }

    func showMarkdown(_ shows: Bool) {
        file?.showsMarkdown = shows
    }

    func closeFile() {
        fileRequest = UUID()
        file = nil
    }

    private func read(
        _ path: String, in folder: ComputerFileFolder, request: UUID
    ) async throws -> (ComputerFileContent, size: Int) {
        do {
            return try await readParts(path, in: folder, request: request)
        } catch ComputerFileError.refused("changed") {
            // An agent often writes the file that the person reads.
            return try await readParts(path, in: folder, request: request)
        }
    }

    private func readParts(
        _ path: String, in folder: ComputerFileFolder, request: UUID
    ) async throws -> (ComputerFileContent, size: Int) {
        var part = try await computer.read(folder.id, path: path, offset: 0, version: nil)
        let first = part
        var data = part.data
        let limit = first.kind == .picture ? ComputerFileLimits.pictureBytes : ComputerFileLimits.textBytes
        while let next = part.next {
            guard fileRequest == request else { throw CancellationError() }
            guard next == data.count, !part.data.isEmpty, data.count < limit else {
                throw ComputerFileError.refused("invalid")
            }
            part = try await computer.read(folder.id, path: path, offset: next, version: first.version)
            data += part.data
        }
        return (ComputerFileContent(kind: first.kind, data: data, isCut: first.isCut), first.size)
    }

    // MARK: - Permission

    /// Handles the refusal of a computer that does not allow the folder any more.
    private func isTurnedOff(_ error: any Error) -> Bool {
        guard error as? ComputerFileError == .refused("not_allowed") else { return false }
        folders.removeAll { $0.id == folder?.id }
        turnOff()
        return true
    }

    private func turnOff() {
        clear()
        folder = nil
        wasTurnedOff = true
    }

    private func clear() {
        closeFile()
        listings = [:]
        openFolders = []
        searchRequest = UUID()
        search = .none
    }
}
