import Foundation
import Observation

/// The files that a computer chat changed, and the diff that is open.
@MainActor
@Observable
final class ComputerChanges {
    enum Failure: Equatable {
        case offline
        case locked(UnlockFailure)
        case notAllowed
        case notFound
        case other

        fileprivate init(_ error: any Error) {
            self =
                switch error as? ComputerChangesError {
                case .connectionLost: .offline
                case .locked(let reason): .locked(reason)
                case .refused("not_allowed"): .notAllowed
                case .refused("not_found"): .notFound
                case .refused, .keyClosed, nil: .other
                }
        }
    }

    /// `nil` until the first list is here, after a refusal, and while the key is closed. Offline keeps the last list.
    private(set) var list: ComputerChangeList?
    private(set) var listFailure: Failure?
    private(set) var openPath: String?
    /// The diff of `openPath`; `nil` while it loads or after a failure.
    private(set) var diff: ComputerFileDiff?
    private(set) var diffFailure: Failure?
    /// A read of the list or of the open diff found the key closed, so what shows can be old. The panel says so.
    private(set) var isPaused = false

    /// The person opened the panel at least one time.
    var isStarted: Bool { listRequest > 0 }

    var nextPath: String? { neighbor(1) }
    var previousPath: String? { neighbor(-1) }

    @ObservationIgnored private let reader: any ComputerChangesReading
    /// The numbers of the last request and of the last answer that counts. A chat can change faster than the
    /// computer answers, so each answer shows until a newer one is here.
    @ObservationIgnored private var listRequest = 0
    @ObservationIgnored private var listAnswer = 0
    /// The last list request that found the key closed.
    @ObservationIgnored private var closedRequest = 0
    @ObservationIgnored private var diffRequest = 0
    @ObservationIgnored private var diffAnswer = 0

    init(reader: any ComputerChangesReading) {
        self.reader = reader
    }

    /// Reads the list. Call it again when the chat changes a file. An open diff follows its file.
    /// A load that the person did not start has `asks: false`, and it never asks for Face ID.
    func load(asks: Bool = true) async {
        listRequest += 1
        let request = listRequest
        let known: ComputerChangedFile?
        do {
            let list = try await reader.list(asks: asks)
            guard request > listAnswer else { return }
            listAnswer = request
            known = self.list?.files.first { $0.path == openPath } ?? diff?.file
            self.list = list
            listFailure = nil
            isPaused = false
        } catch ComputerChangesError.keyClosed {
            closedRequest = max(closedRequest, request)
            if request > listAnswer, list != nil {
                isPaused = true
                listFailure = nil
            }
            return
        } catch {
            guard request > listAnswer else { return }
            listAnswer = request
            let failure = Failure(error)
            listFailure = failure
            if failure != .offline {
                list = nil
                isPaused = false
                if openPath != nil { dropDiff(failure) }
            }
            return
        }
        await follow(known, asks: asks)
        // This answer can be older than the change that a later request could not read.
        if closedRequest > request { await load(asks: false) }
    }

    func open(_ path: String) async {
        openPath = path
        dropDiff(nil)
        await read(path)
    }

    func openNext() async {
        if let nextPath { await open(nextPath) }
    }

    func openPrevious() async {
        if let previousPath { await open(previousPath) }
    }

    func tryDiffAgain() async {
        guard let openPath else { return }
        // A list that the computer or the person refused took the diff with it.
        if list == nil { await load() } else { await read(openPath) }
    }

    func close() {
        openPath = nil
        dropDiff(nil)
    }

    /// Brings the open diff to the state of a new list.
    private func follow(_ known: ComputerChangedFile?, asks: Bool) async {
        guard let openPath, let list else { return }
        if let file = list.files.first(where: { $0.path == openPath }) {
            if file != diff?.file { await read(openPath, asks: asks) }
        } else if let known, let path = newPath(of: known, in: list) {
            // An open diff stays until the new one is here, because the key can be closed.
            if diff == nil { self.openPath = path }
            await read(path, asks: asks)
        } else if list.isCut {
            // The file can be after the end of the list.
            await read(openPath, asks: asks)
        } else {
            dropDiff(.notFound)
        }
    }

    /// Finds a file that left its path. The computer names each file by its path before the chat.
    private func newPath(of file: ComputerChangedFile, in list: ComputerChangeList) -> String? {
        guard file.change != .added else { return nil }
        let origin = file.oldPath ?? file.path
        return list.files.first { ($0.oldPath ?? $0.path) == origin && $0.change != .added }?.path
    }

    /// Takes the diff away. An answer that is still on its way no longer counts.
    private func dropDiff(_ failure: Failure?) {
        diff = nil
        diffFailure = failure
        diffAnswer = diffRequest
    }

    private func read(_ path: String, asks: Bool = true) async {
        diffRequest += 1
        let request = diffRequest
        if asks { diffFailure = nil }
        do {
            let diff = try await reader.diff(path, asks: asks)
            guard request > diffAnswer else { return }
            diffAnswer = request
            openPath = path
            self.diff = diff
            diffFailure = nil
            // The key can be open again.
            if isPaused { await load(asks: false) }
        } catch ComputerChangesError.keyClosed {
            if request > diffAnswer, diffFailure == nil { isPaused = true }
        } catch {
            guard request > diffAnswer else { return }
            diffAnswer = request
            openPath = path
            diffFailure = Failure(error)
            // The computer no longer shows this file, so the phone does not show it from memory.
            if diffFailure != .offline { diff = nil }
        }
    }

    private func neighbor(_ step: Int) -> String? {
        guard let files = list?.files, let index = files.firstIndex(where: { $0.path == openPath }),
            files.indices.contains(index + step)
        else { return nil }
        return files[index + step].path
    }
}
