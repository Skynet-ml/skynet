import Foundation
import Observation
import SkynetCore

/// Loads the data of the account. The file stays in memory: the app writes no content of the account to disk.
@MainActor @Observable
final class AccountExportModel {
    private(set) var file: Data?
    private(set) var failure: RequestFailure?

    private let client: SignedInClient
    private let pollInterval: Duration
    private var loads = AnswerOrder()
    /// A retry after a lost connection continues the build. It does not start a new one.
    private var hasStarted = false

    init(client: SignedInClient, pollInterval: Duration = .seconds(3)) {
        self.client = client
        self.pollInterval = pollInterval
    }

    func load() async {
        let number = loads.start()
        failure = nil
        do {
            try await build()
            let link: AccountExportLink = try await answer(.linkAccountExport)
            // The link does not name its format, and another device can replace the export before the link.
            let linked: AccountExportStatus = try await answer(.accountExportStatus)
            guard linked.format == "json" else { throw RequestFailure.server }
            let response = try await client.download(link.url)
            guard response.status == 200 else { throw RequestFailure.server }
            // The person can close the sheet while the file loads.
            guard !Task.isCancelled, loads.accepts(number) else { return }
            file = response.body
            failure = nil
        } catch {
            guard !Task.isCancelled, loads.accepts(number) else { return }
            failure = RequestFailure(thrown: error)
            if failure != .offline { hasStarted = false }
        }
    }

    /// Returns when the server has the JSON file.
    private func build() async throws {
        var export: AccountExportStatus = try await answer(hasStarted ? .accountExportStatus : .startAccountExport)
        hasStarted = true
        while true {
            if export.state == .building {
                try await Task.sleep(for: pollInterval)
                export = try await answer(.accountExportStatus)
            } else if export.state == .none || (export.format ?? "json") != "json" {
                // The file expired before a retry, or another device started this build before the phone asked for
                // its own. The server keeps one export for each account.
                export = try await answer(.startAccountExport)
            } else if export.state == .ready {
                return
            } else {
                throw RequestFailure.server
            }
        }
    }

    private func answer<Answer: Decodable>(_ request: SessionRequest) async throws -> Answer {
        let response = try await client.send(request)
        guard (200..<300).contains(response.status) else { throw RequestFailure(response) }
        return try JSONDecoder().decode(Answer.self, from: response.body)
    }
}
