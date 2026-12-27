import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

extension ChatClient {
    /// Take back messages that the agent did not read yet. `delivered` names the ones that it read.
    /// The server names an id in neither list while the agent takes it, or when it does not have it any more.
    func withdraw(_ ids: [String], steerKey: String) async throws -> (ids: Set<String>, delivered: Set<String>) {
        let answer = try await post(
            "/optimizations/agent-steer/withdraw",
            ["steer_key": .string(steerKey), "ids": .array(ids.map(ChatJSON.string))])
        guard let back = answer["ids"]?.array else { throw ChatFailure.unreadable }
        return (
            Set(back.compactMap(\.string)), Set((answer["delivered"]?.array ?? []).compactMap(\.string))
        )
    }
}
