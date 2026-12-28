import Foundation
import Observation

/// The photos and files of one draft for a computer chat. It sends one file at a time.
///
/// A failed file stays in the draft until the person removes it or tries again.
@MainActor
@Observable
final class ComputerAttachmentUploads {
    enum Failure: Equatable {
        case tooLarge
        case unsupportedType
        case storageFull
        /// The disk of the computer has too little space.
        case diskFull
        case tooManyUploads
        case unreadable
        case notSent

        /// The same file fails again for a reason that is in the file.
        var canTryAgain: Bool { self != .tooLarge && self != .unsupportedType }
    }

    enum Phase: Equatable {
        case waiting
        case sending
        case waitingForConnection
        /// The computer did not answer some tries in a row, with a connection that looks good.
        case noAnswer
        /// It goes on after the person opens the command key.
        case locked(UnlockFailure)
        case ready(mediaID: String)
        case failed(Failure)

        fileprivate var isPaused: Bool {
            switch self {
            case .waitingForConnection, .noAnswer, .locked: true
            case .waiting, .sending, .ready, .failed: false
            }
        }
    }

    struct Item: Identifiable, Equatable {
        let id: UUID
        fileprivate(set) var name: String
        fileprivate(set) var phase: Phase
        /// From 0 to 1.
        fileprivate(set) var progress: Double = 0
        /// Before the computer stored the file, or when the person took its message back. A file that is not ready
        /// has no time.
        fileprivate var storedAfter: ContinuousClock.Instant?
    }

    private struct Source {
        var file: ComputerAttachmentFile
        var isPrepared = false
        /// The transfer that is open on the computer.
        var transferID: String?
        /// The time of the first end. All parts arrived, but the answer to the end did not.
        var endedAt: ContinuousClock.Instant?
        /// The begin with no answer. The computer may have a transfer for it, with an id that the phone does not know.
        var unansweredOffer: ComputerAttachmentOffer?

        var mayBeOpen: Bool { transferID != nil || unansweredOffer != nil }
    }

    /// A transfer that the computer must still delete.
    private enum Abandoned {
        case transfer(String)
        case unanswered(ComputerAttachmentOffer)
    }

    private struct Removed: Error {}

    private(set) var items: [Item] = []
    /// The person picked more files than a message can have.
    private(set) var hasTooManyFiles = false

    /// The media ids of the files that are on the computer, in the order of the draft.
    var mediaIDs: [String] {
        items.compactMap { item in
            if case .ready(let mediaID) = item.phase { mediaID } else { nil }
        }
    }

    /// Every file of the draft is on the computer, so the message can go.
    var isReady: Bool { mediaIDs.count == items.count }

    func hasUnseenImage() async -> Bool {
        // Each image that goes to the computer gets one of these names from `photos`.
        guard items.contains(where: { $0.name.hasSuffix(".jpg") || $0.name.hasSuffix(".gif") }) else { return false }
        return await sender.modelSeesNoImages()
    }

    @ObservationIgnored private let sender: any ComputerAttachmentSending
    @ObservationIgnored private let photos: any ComputerPhotoPreparing
    @ObservationIgnored private var sources: [UUID: Source] = [:]
    @ObservationIgnored private var abandoned: [Abandoned] = []
    /// `waitingForConnection`, `noAnswer` or `locked` while nothing can go. Then no item is `waiting`, so each
    /// file that did not go offers "Try again".
    @ObservationIgnored private var pause: Phase?
    @ObservationIgnored private var isClosed = false
    /// The answers that did not come since the last one that brought a file further.
    @ObservationIgnored private var lostAnswers = 0
    /// The time before another try.
    @ObservationIgnored var retryPause: Duration
    @ObservationIgnored private let now: () -> ContinuousClock.Instant
    @ObservationIgnored private var worker: Task<Void, Never>?

    init(
        sender: any ComputerAttachmentSending, photos: any ComputerPhotoPreparing, retryPause: Duration = .seconds(3),
        now: @escaping () -> ContinuousClock.Instant = { .now }
    ) {
        self.sender = sender
        self.photos = photos
        self.retryPause = retryPause
        self.now = now
    }

    func add(_ files: [ComputerAttachmentFile]) {
        guard !isClosed else {
            for file in files { delete(file.url) }
            return
        }
        let room = max(0, ComputerAttachmentLimits.filesPerMessage - items.count)
        hasTooManyFiles = files.count > room
        for file in files.dropFirst(room) { delete(file.url) }
        for file in files.prefix(room) {
            let id = UUID()
            sources[id] = Source(file: file)
            items.append(Item(id: id, name: file.name, phase: .waiting))
        }
        resume()
    }

    /// Cancels a file that is on its way, and takes any other file out of the draft.
    func remove(_ id: UUID) {
        items.removeAll { $0.id == id }
        hasTooManyFiles = false
        guard let source = sources.removeValue(forKey: id) else { return }
        delete(source.file.url)
        abandon(source)
        start()
    }

    func hasRoom(for count: Int) -> Bool { items.count + count <= ComputerAttachmentLimits.filesPerMessage }

    /// Puts back the files of a message. They are on the computer, so nothing goes again. The computer starts
    /// their age again.
    func add(mediaIDs: [String], names: [String]) {
        items += zip(mediaIDs, names).map { mediaID, name in
            Item(id: UUID(), name: name, phase: .ready(mediaID: mediaID), progress: 1, storedAfter: now())
        }
        // The person can pick files while the computer answers.
        hasTooManyFiles = !hasRoom(for: 0)
    }

    /// Takes out the files that went with a message.
    func remove(mediaIDs: [String]) {
        for item in items {
            if case .ready(let mediaID) = item.phase, mediaIDs.contains(mediaID) { remove(item.id) }
        }
    }

    /// The computer does not have one of these files, and does not say which one. It deletes a file that no message
    /// used for a day, so the newer files stay. When no file is that old, the phone does not know, and all go.
    func removeMissing(mediaIDs: [String]) {
        let old = items.filter { item in
            item.storedAfter.map { now() - $0 >= ComputerAttachmentLimits.unusedLifetime } ?? true
        }
        let expired = old.compactMap { item in
            if case .ready(let mediaID) = item.phase, mediaIDs.contains(mediaID) { mediaID } else { nil }
        }
        remove(mediaIDs: expired.isEmpty ? mediaIDs : expired)
    }

    /// The chat closed. A photo can finish its load after that, so the draft takes no file any more.
    func close() {
        isClosed = true
        removeAll()
    }

    /// Empties the draft.
    func removeAll() {
        for item in items { remove(item.id) }
    }

    func tryAgain(_ id: UUID) {
        switch phase(of: id) {
        case .failed(let failure) where failure.canTryAgain:
            update(id) { $0.phase = .waiting }
            resume()
        case .waitingForConnection, .noAnswer, .locked:
            resume()
        default:
            break
        }
    }

    /// Call it when the phone reaches the computer again, also on another network. It never asks for Face ID:
    /// with a closed command key each file waits for "Try again".
    func connectionReturned(isUnlocked: Bool) {
        guard pause == .waitingForConnection || pause == .noAnswer else { return }
        if isUnlocked {
            resume()
        } else if items.contains(where: { $0.phase == pause }) {
            halt(.locked(.cancelled))
        }
    }

    /// A new file and "Try again" also try the connection and the key.
    private func resume() {
        pause = nil
        lostAnswers = 0
        for item in items where item.phase.isPaused {
            update(item.id) { $0.phase = .waiting }
        }
        start()
    }

    // MARK: - Sending

    private func start() {
        guard worker == nil, pause == nil else { return }
        worker = Task {
            await run()
            worker = nil
        }
    }

    private func run() async {
        while pause == nil {
            if let next = abandoned.first {
                // The computer takes no new file while this transfer is open.
                do {
                    try await clear(next)
                } catch ComputerAttachmentError.connectionLost {
                    halt(.waitingForConnection)
                } catch ComputerAttachmentError.answerLost {
                    await waitForNextTry()
                } catch ComputerAttachmentError.locked(let reason) {
                    halt(.locked(reason))
                } catch {
                    abandoned.removeFirst()
                }
            } else if let id = nextFile {
                await send(id)
            } else {
                return
            }
        }
    }

    /// Nothing tells the phone to go on while the connection stays, so it tries again by itself.
    private func waitForNextTry() async {
        guard lostAnswers < Self.retries else { return halt(.noAnswer) }
        lostAnswers += 1
        try? await Task.sleep(for: retryPause)
    }

    private static let retries = 3

    /// A file with an open transfer goes first, because the computer refuses any other file until then.
    private var nextFile: UUID? {
        let waiting = items.filter { $0.phase == .waiting }
        return (waiting.first { sources[$0.id]?.mayBeOpen == true } ?? waiting.first)?.id
    }

    /// Clears the first abandoned transfer. A lost answer keeps it for the next try.
    private func clear(_ first: Abandoned) async throws {
        switch first {
        case .transfer(let transferID):
            try await sender.cancel(transferID)
            lostAnswers = 0
            abandoned.removeFirst()
        case .unanswered(let offer):
            // The same begin again gives the id of the open transfer.
            abandoned[0] = .transfer(try await sender.begin(offer).id)
        }
    }

    private func abandon(_ source: Source) {
        if let offer = source.unansweredOffer {
            abandoned.append(.unanswered(offer))
        } else if let transferID = source.transferID {
            abandoned.append(.transfer(transferID))
        }
    }

    private func halt(_ phase: Phase) {
        pause = phase
        for item in items where item.phase == .waiting || item.phase == .sending || item.phase.isPaused {
            update(item.id) { $0.phase = phase }
        }
    }

    private func send(_ id: UUID) async {
        update(id) { $0.phase = .sending }
        do {
            let mediaID = try await upload(id)
            lostAnswers = 0
            let storedAfter = sources[id]?.endedAt
            update(id) {
                $0.phase = .ready(mediaID: mediaID)
                $0.progress = 1
                $0.storedAfter = storedAfter
            }
            if let source = sources.removeValue(forKey: id) { delete(source.file.url) }
        } catch is Removed {
            return
        } catch ComputerAttachmentError.connectionLost {
            halt(.waitingForConnection)
        } catch ComputerAttachmentError.answerLost {
            await waitForNextTry()
            update(id) { if $0.phase == .sending { $0.phase = .waiting } }
        } catch ComputerAttachmentError.locked(let reason) {
            halt(.locked(reason))
        } catch {
            if let source = sources[id] { abandon(source) }
            sources[id]?.transferID = nil
            sources[id]?.endedAt = nil
            sources[id]?.unansweredOffer = nil
            update(id) {
                $0.phase = .failed(Self.failure(error))
                $0.progress = 0
            }
        }
    }

    private func upload(_ id: UUID) async throws -> String {
        if let source = sources[id], source.endedAt != nil, let transferID = source.transferID {
            do {
                return try await end(id, transferID)
            } catch ComputerAttachmentError.refused("not_found") {
                sources[id]?.endedAt = nil
                sources[id]?.transferID = nil
            }
        }
        let file = try await preparedFile(id)
        let reader = ComputerAttachmentReader(url: file.url)
        let size = try reader.size()
        guard size <= (file.isImage ? ComputerAttachmentLimits.imageBytes : ComputerAttachmentLimits.fileBytes) else {
            throw ComputerAttachmentError.refused("too_large")
        }
        let offer = ComputerAttachmentOffer(
            name: file.name, type: file.type, size: size, sha256: try await reader.sha256())
        do {
            return try await transfer(id, offer, reader)
        } catch ComputerAttachmentError.refused(let code) where code == "not_found" || code == "wrong_part" {
            // The computer dropped the transfer, or waits for another part. It says where to go on.
            return try await transfer(id, offer, reader)
        }
    }

    private func transfer(
        _ id: UUID, _ offer: ComputerAttachmentOffer, _ reader: ComputerAttachmentReader
    ) async throws -> String {
        try checkPresent(id)
        let open: ComputerAttachmentTransfer
        do {
            open = try await begin(id, offer)
        } catch let error as ComputerAttachmentError where error == .connectionLost || error == .answerLost {
            if sources[id] == nil { abandoned.append(.unanswered(offer)) }
            sources[id]?.unansweredOffer = offer
            throw error
        }
        guard sources[id] != nil else {
            abandoned.append(.transfer(open.id))
            throw Removed()
        }
        sources[id]?.unansweredOffer = nil
        sources[id]?.transferID = open.id
        let parts = (offer.size + ComputerAttachmentLimits.partBytes - 1) / ComputerAttachmentLimits.partBytes
        guard (0...parts).contains(open.nextPart) else { throw ComputerAttachmentError.refused("invalid") }
        for index in open.nextPart..<parts {
            showProgress(id, parts: index, of: offer.size)
            let data = try await reader.part(index)
            try checkPresent(id)
            try await sender.part(open.id, index: index, data: data)
            lostAnswers = 0
            try checkPresent(id)
        }
        showProgress(id, parts: parts, of: offer.size)
        sources[id]?.endedAt = now()
        return try await end(id, open.id)
    }

    /// The computer is busy for 30 seconds after the last part of a transfer that this phone forgot, for example
    /// because the system stopped the app. Another chat of this phone can also have a transfer on its way.
    private func begin(_ id: UUID, _ offer: ComputerAttachmentOffer) async throws -> ComputerAttachmentTransfer {
        for _ in 0..<Self.busyPauses {
            do {
                return try await sender.begin(offer)
            } catch ComputerAttachmentError.refused("busy") {
                try await Task.sleep(for: retryPause)
                try checkPresent(id)
            }
        }
        return try await sender.begin(offer)
    }

    private static let busyPauses = 11

    private func end(_ id: UUID, _ transferID: String) async throws -> String {
        let mediaID = try await sender.end(transferID)
        try checkPresent(id)
        return mediaID
    }

    /// Never sends an image that `photos` did not prepare, because it can hold the location.
    private func preparedFile(_ id: UUID) async throws -> ComputerAttachmentFile {
        guard let source = sources[id] else { throw Removed() }
        if source.isPrepared { return source.file }
        if !source.file.isImage, try await !ComputerAttachmentReader(url: source.file.url).isImage() {
            sources[id]?.isPrepared = true
            return source.file
        }
        let prepared = try await photos.prepare(source.file, maxBytes: ComputerAttachmentLimits.imageBytes)
        guard sources[id] != nil else {
            delete(prepared.url)
            throw Removed()
        }
        if prepared.url != source.file.url { delete(source.file.url) }
        sources[id]?.file = prepared
        sources[id]?.isPrepared = true
        update(id) { $0.name = prepared.name }
        return prepared
    }

    // MARK: - State

    private func checkPresent(_ id: UUID) throws {
        if sources[id] == nil { throw Removed() }
    }

    private func showProgress(_ id: UUID, parts: Int, of size: Int) {
        let sent = min(parts * ComputerAttachmentLimits.partBytes, size)
        update(id) { $0.progress = size == 0 ? 1 : Double(sent) / Double(size) }
    }

    private func phase(of id: UUID) -> Phase? {
        items.first { $0.id == id }?.phase
    }

    private func update(_ id: UUID, _ change: (inout Item) -> Void) {
        guard let index = items.firstIndex(where: { $0.id == id }) else { return }
        change(&items[index])
    }

    private func delete(_ url: URL) {
        try? FileManager.default.removeItem(at: url)
    }

    private static func failure(_ error: any Error) -> Failure {
        guard case ComputerAttachmentError.refused(let code) = error else { return .unreadable }
        return switch code {
        case "too_large": .tooLarge
        case "unsupported_type": .unsupportedType
        case "storage_full": .storageFull
        case "disk_full": .diskFull
        case "rate_limited": .tooManyUploads
        default: .notSent
        }
    }
}
