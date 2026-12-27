import Foundation
import Observation

/// The files that a computer chat changed, and the diff that is open.
@MainActor
@Observable
final class ComputerChanges {
    enum Failure: Equatable {
        case offline
        case notAllowed
        case notFound
        case other

        fileprivate init(_ error: any Error) {
            self =
                switch error as? ComputerChangesError {
                case .connectionLost: .offline
                case .refused("not_allowed"): .notAllowed
                case .refused("not_found"): .notFound
                case .refused, nil: .other
                }
        }
    }

    /// `nil` until the first list is here. A failed load keeps the last list.
    private(set) var list: ComputerChangeList?
    private(set) var listFailure: Failure?
    private(set) var openPath: String?
    /// The diff of `openPath`; `nil` while it loads or after a failure.
    private(set) var diff: ComputerFileDiff?
    private(set) var diffFailure: Failure?

    var nextPath: String? { neighbor(1) }
    var previousPath: String? { neighbor(-1) }

    @ObservationIgnored private let reader: any ComputerChangesReading
    /// Only the answer to the newest request counts.
    @ObservationIgnored private var listRequest = 0
    @ObservationIgnored private var diffRequest = 0

    init(reader: any ComputerChangesReading) {
        self.reader = reader
    }

    /// Reads the list. Call it again when the chat changes a file. An open diff follows its file.
    func load() async {
        listRequest += 1
        let request = listRequest
        do {
            let list = try await reader.list()
            guard request == listRequest else { return }
            self.list = list
            listFailure = nil
        } catch {
            guard request == listRequest else { return }
            listFailure = Failure(error)
            return
        }
        if let openPath, let file = list?.files.first(where: { $0.path == openPath }), file != diff?.file {
            await read(openPath)
        }
    }

    func open(_ path: String) async {
        openPath = path
        diff = nil
        await read(path)
    }

    func openNext() async {
        if let nextPath { await open(nextPath) }
    }

    func openPrevious() async {
        if let previousPath { await open(previousPath) }
    }

    func tryDiffAgain() async {
        if let openPath { await read(openPath) }
    }

    func close() {
        openPath = nil
        diff = nil
        diffFailure = nil
        diffRequest += 1
    }

    private func read(_ path: String) async {
        diffRequest += 1
        let request = diffRequest
        diffFailure = nil
        do {
            let diff = try await reader.diff(path)
            guard request == diffRequest else { return }
            self.diff = diff
        } catch {
            guard request == diffRequest else { return }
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
