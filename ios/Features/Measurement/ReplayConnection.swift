#if DEVELOPMENT
import Foundation
import SkynetCore
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// Replays `answer` in the shape and at the speed of a fast model: 40 events in one second.
struct ReplayConnection: EventStreamConnection {
    struct Patch: Codable { let chunk: String }

    let answer: String
    var interval: Duration = .milliseconds(25)

    func open(_ request: URLRequest) async throws -> EventStream {
        var chunks: [[UInt8]] = []
        var rest = answer[...]
        while !rest.isEmpty {
            let data = String(decoding: try JSONEncoder().encode(Patch(chunk: String(rest.prefix(12)))), as: UTF8.self)
            chunks.append(Array("event: message_patch\ndata: \(data)\n\n".utf8))
            rest = rest.dropFirst(12)
        }
        return eventStream(from: PacedChunks(chunks: chunks, interval: interval))
    }
}

private struct PacedChunks: AsyncSequence, Sendable {
    let chunks: [[UInt8]]
    let interval: Duration

    struct Iterator: AsyncIteratorProtocol {
        var chunks: IndexingIterator<[[UInt8]]>
        let interval: Duration

        mutating func next() async throws -> [UInt8]? {
            guard let chunk = chunks.next() else { return nil }
            try await Task.sleep(for: interval)
            return chunk
        }
    }

    func makeAsyncIterator() -> Iterator {
        Iterator(chunks: chunks.makeIterator(), interval: interval)
    }
}
#endif
