import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The requests for the stored chats: list, search, read, rename and delete.
///
/// `sender` adds the access token. It must not use a local cache.
public struct ChatHistoryClient: Sendable {
    /// The server's largest page of the list.
    static let largestPage = 100

    private static let root = "/agent/conversations"

    private let host: URL
    private let sender: any ChatRequestSender

    public init(host: URL, sender: any ChatRequestSender) {
        self.host = host
        self.sender = sender
    }

    /// One page of the list. A row that cannot be read is nil, so that the page keeps its length.
    func chats(search: String, limit: Int, offset: Int) async throws -> [ChatSummary?] {
        let query = [
            ("q", search.isEmpty ? nil : search), ("previews", "false"), ("limit", "\(limit)"),
            ("offset", "\(offset)"),
        ]
        guard let rows = try await send("GET", Self.root, query: query).array else { throw ChatFailure.unreadable }
        return rows.map(ChatSummary.init)
    }

    /// The newest messages of a chat, or the ones before a message.
    func page(_ id: String, limit: Int, before: Int?) async throws -> ChatPage {
        let query = [("limit", "\(limit)"), ("before_id", before.map(String.init))]
        guard let page = ChatPage(try await send("GET", "\(Self.root)/\(id)", query: query)) else {
            throw ChatFailure.unreadable
        }
        return page
    }

    func rename(_ id: String, to title: String) async throws -> ChatSummary {
        let answer = try await send("PATCH", "\(Self.root)/\(id)", body: .object(["title": .string(title)]))
        guard let chat = ChatSummary(answer) else { throw ChatFailure.unreadable }
        return chat
    }

    func delete(_ id: String) async throws {
        _ = try await send("DELETE", "\(Self.root)/\(id)")
    }

    private func send(
        _ method: String, _ path: String, query: [(String, String?)] = [], body: ChatJSON? = nil
    ) async throws -> ChatJSON {
        var url = host.appending(path: path)
        // `+` stays out of the allowed set: the server reads a bare `+` in a query as a space.
        let allowed = CharacterSet(
            charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
        let items = query.compactMap { name, value in
            value?.addingPercentEncoding(withAllowedCharacters: allowed).map { "\(name)=\($0)" }
        }
        if !items.isEmpty, var parts = URLComponents(url: url, resolvingAgainstBaseURL: false) {
            parts.percentEncodedQuery = items.joined(separator: "&")
            url = parts.url ?? url
        }
        var request = URLRequest(url: url)
        request.httpMethod = method
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONEncoder().encode(body)
        }
        let answer: (status: Int, body: Data)
        do { answer = try await sender.send(request) } catch { throw ChatFailure(error) }
        guard (200..<300).contains(answer.status) else {
            throw ChatFailure(status: answer.status, body: answer.body)
        }
        if answer.body.isEmpty { return .null }
        guard let json = try? JSONDecoder().decode(ChatJSON.self, from: answer.body) else {
            throw ChatFailure.unreadable
        }
        return json
    }
}
