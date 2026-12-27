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

    /// Condense the older messages now. It ends with its connection, has no turn to join and costs money, so it is
    /// never repeated here.
    ///
    /// `history: "stored"` is not in the server yet: today's route requires the whole `chat_history` and answers 422.
    func compact(
        conversationID: String, model: String?, reasoningEffort: String?
    ) async throws -> AsyncThrowingStream<ChatEvent, any Error> {
        var fields: [String: ChatJSON] = ["conversation_id": .string(conversationID), "history": .string("stored")]
        fields["model"] = model.map(ChatJSON.string)
        fields["reasoning_effort"] = reasoningEffort.map(ChatJSON.string)
        let stream: EventStream
        do {
            stream = try await streams.open(try request(Self.root + "/compact", body: .object(fields)))
        } catch let EventStreamError.status(status) where status < 500 {
            throw ChatFailure.refused(status: status, code: nil)
        } catch {
            throw Self.failure(error)
        }
        return AsyncThrowingStream { events in
            let task = Task {
                do {
                    for try await event in stream {
                        if let frame = ChatFrame(id: nil, event: event.name, data: event.data) {
                            events.yield(frame.event)
                        }
                    }
                    events.finish()
                } catch {
                    events.finish(throwing: Self.failure(error))
                }
            }
            events.onTermination = { _ in task.cancel() }
        }
    }
}
