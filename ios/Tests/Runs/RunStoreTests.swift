import Foundation
import SkynetCore
import Testing
@testable import Skynet

@MainActor @Suite struct RunStoreTests {
    @Test func theListStoreFollowsItsModel() async {
        let server = RunsFixedServer(
            json: #"{"items":[{"optimization_id":"r1","name":"One","status":"success","username":"dana"}],"total":1}"#)
        let store = RunListStore(RunListModel(connection: server, me: "dana"))
        #expect(store.state.content == .loading)
        await store.model.refresh()
        #expect(store.state.runs.map(\.name) == ["One"])
    }

    @Test func theDetailStoreFollowsItsModel() async {
        let server = RunsFixedServer(json: #"{"optimization_id":"r1","status":"success","username":"dana"}"#)
        let store = RunDetailStore(RunDetailModel(runID: "r1", connection: server, me: "dana"))
        await store.model.refresh()
        #expect(store.state.run?.status == .success)
    }

    @Test func noNetworkShowsAsOffline() async {
        let store = RunListStore(RunListModel(connection: RunsFixedServer(json: nil), me: "dana"))
        await store.model.refresh()
        #expect(store.state.content == .failed(.unreachable))
        #expect(store.state.isOffline)
    }
}

/// Answers each request with the same JSON, or with no answer.
struct RunsFixedServer: RunsConnection {
    let json: String?

    func send(_ request: RunsRequest) async throws -> RunsResponse {
        guard let json else { throw URLError(.notConnectedToInternet) }
        return RunsResponse(status: 200, body: Data(json.utf8))
    }

    func events(_ request: RunsRequest) async throws -> AsyncThrowingStream<RunsServerEvent, any Error> {
        throw URLError(.notConnectedToInternet)
    }
}
