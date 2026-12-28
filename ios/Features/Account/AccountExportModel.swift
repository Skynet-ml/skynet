import Foundation
import Observation
import SkynetCore

/// Loads the data of the account. The file stays in memory: the app writes no content of the account to disk.
@MainActor @Observable
final class AccountExportModel {
    private(set) var file: Data?
    private(set) var failure: RequestFailure?

    private let client: SignedInClient
    private var loads = AnswerOrder()

    init(client: SignedInClient) {
        self.client = client
    }

    func load() async {
        let number = loads.start()
        failure = nil
        do {
            let response = try await client.send(.accountExport)
            guard response.status == 200 else { throw RequestFailure(response) }
            // The person can close the sheet while the file loads.
            guard !Task.isCancelled, loads.accepts(number) else { return }
            file = response.body
            failure = nil
        } catch {
            guard !Task.isCancelled, loads.accepts(number) else { return }
            failure = RequestFailure(thrown: error)
        }
    }
}
