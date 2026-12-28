import Foundation

@testable import SkynetCore

#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The remote control routes. A test answers each request and writes each stream.
actor PairingServer: ChatRequestSender, EventStreamConnection {
    private(set) var requests: [URLRequest] = []
    private var answers: [(status: Int, body: String)] = []
    private var failure: (any Error)?
    private var streams: [EventStream.Continuation] = []
    private var openFailure: (any Error)?
    private var slowPost: (stream: AsyncStream<Void>, continuation: AsyncStream<Void>.Continuation)?

    var routes: [String] { requests.map { "\($0.httpMethod ?? "") \($0.url?.path ?? "")" } }
    var opened: Int { streams.count }

    /// The messages of the last POST.
    var posted: [String] {
        guard let body = requests.last(where: { $0.httpMethod == "POST" })?.httpBody else { return [] }
        return (try? JSONDecoder().decode([String: [String]].self, from: body))?["messages"] ?? []
    }

    var server: RemoteControlServer { RemoteControlServer(requests: self, streams: self) }

    func answer(_ status: Int, _ body: String = "") { answers.append((status, body)) }
    func fail(with error: (any Error)?) { failure = error }
    func failToOpen(with error: (any Error)?) { openFailure = error }

    /// The next requests get no answer before `endSlowPost`.
    func startSlowPost() { slowPost = AsyncStream.makeStream(of: Void.self) }
    func endSlowPost() { slowPost?.continuation.finish() }

    func send(_ request: URLRequest) async throws -> (status: Int, body: Data) {
        requests.append(request)
        if let slowPost {
            for await _ in slowPost.stream {}
            try Task.checkCancellation()
        }
        if let failure { throw failure }
        guard !answers.isEmpty else { return (202, Data()) }
        let answer = answers.removeFirst()
        return (answer.status, Data(answer.body.utf8))
    }

    func open(_ request: URLRequest) async throws -> EventStream {
        requests.append(request)
        if let openFailure { throw openFailure }
        let (stream, continuation) = EventStream.makeStream()
        streams.append(continuation)
        return stream
    }

    func emit(_ name: String, _ data: String = "{}", id: String = "") {
        streams.last?.yield(ServerSentEvent(name: name, data: data, lastEventID: id))
    }

    func emit(text: String, from computerID: String, id: String = "1") throws {
        let data = try JSONEncoder().encode(["computer_id": computerID, "text": text])
        emit("message", String(decoding: data, as: UTF8.self), id: id)
    }

    func breakStream(_ error: any Error = URLError(.networkConnectionLost)) { streams.last?.finish(throwing: error) }
}
