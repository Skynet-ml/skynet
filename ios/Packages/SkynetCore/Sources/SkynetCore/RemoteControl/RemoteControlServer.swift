import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// A computer of the account in the registry.
public struct RegisteredComputer: Decodable, Equatable, Sendable {
    public let name: String
    /// Names the row. It says nothing about the computer.
    public let removalID: String
    /// False: this phone is not paired, and each field below is nil.
    public let isPaired: Bool
    public let id: String?
    public let pairingID: String?
    public let platform: String?
    public let isPhoneControlOn: Bool?
    public let lastSeen: Date?

    private enum CodingKeys: String, CodingKey {
        case name, id, platform
        case removalID = "removal_id"
        case isPaired = "paired"
        case pairingID = "pairing_id"
        case isPhoneControlOn = "enabled"
        case lastSeen = "last_seen_at"
    }

    public init(from decoder: any Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        name = try fields.decode(String.self, forKey: .name)
        removalID = try fields.decode(String.self, forKey: .removalID)
        isPaired = try fields.decode(Bool.self, forKey: .isPaired)
        id = try fields.decodeIfPresent(String.self, forKey: .id)
        pairingID = try fields.decodeIfPresent(String.self, forKey: .pairingID)
        platform = try fields.decodeIfPresent(String.self, forKey: .platform)
        isPhoneControlOn = try fields.decodeIfPresent(Bool.self, forKey: .isPhoneControlOn)
        lastSeen = try fields.decodeIfPresent(String.self, forKey: .lastSeen).flatMap { ChatJSON.string($0).date }
    }
}

/// The remote control routes of the server for this phone. Each error is a `RelayFailure`.
public struct RemoteControlServer: Sendable {
    /// One text of a computer, with the place to continue.
    struct Message: Sendable {
        let id: String?
        let computerID: String
        let text: String
    }

    private static let path = "/remote-control"

    private let requests: any ChatRequestSender
    private let streams: any EventStreamConnection

    public init(requests: any ChatRequestSender, streams: any EventStreamConnection) {
        self.requests = requests
        self.streams = streams
    }

    public func computers() async throws -> [RegisteredComputer] {
        let body = try await send("GET", "computers")
        guard let computers = try? JSONDecoder().decode([RegisteredComputer].self, from: body) else {
            throw RelayFailure.refused(code: "unreadable")
        }
        return computers
    }

    /// Removes the pairing of this phone.
    public func removePairing(_ pairingID: String) async throws {
        _ = try await send("DELETE", "phones/\(pairingID)")
    }

    public func route(to computerID: String) -> any RemoteRoute {
        ComputerRoute(server: self, computerID: computerID)
    }

    /// The pairing messages of all computers of the account.
    func pairingMessages(after lastEventID: String?) async throws -> AsyncThrowingStream<Message, any Error> {
        try await stream("pairing", after: lastEventID) { try Self.message(of: $0) }
    }

    func post(_ texts: [String], to computerID: String) async throws {
        _ = try await send(
            "POST", "computers/\(computerID)/commands", body: JSONEncoder().encode(["messages": texts]))
    }

    fileprivate func frames(of computerID: String, after lastEventID: String?) async throws
        -> AsyncThrowingStream<RelayFrame, any Error>
    {
        struct Ready: Decodable { let computer_online: Bool }
        return try await stream("computers/\(computerID)/events", after: lastEventID) { event in
            switch event.name {
            case "ready":
                .computerOnline(try JSONDecoder().decode(Ready.self, from: Data(event.data.utf8)).computer_online)
            case "computer_online": .computerOnline(true)
            case "computer_offline": .computerOnline(false)
            default: try Self.message(of: event).map { .message(id: $0.id, body: Data($0.text.utf8)) }
            }
        }
    }

    private static func message(of event: ServerSentEvent) throws -> Message? {
        struct Body: Decodable { let computer_id, text: String }
        guard event.name == "message" else { return nil }
        let body = try JSONDecoder().decode(Body.self, from: Data(event.data.utf8))
        return Message(
            id: event.lastEventID.isEmpty ? nil : event.lastEventID, computerID: body.computer_id, text: body.text)
    }

    /// Reads a stream until its last frame, `closed`.
    private func stream<Value: Sendable>(
        _ route: String, after lastEventID: String?, read: @escaping @Sendable (ServerSentEvent) throws -> Value?
    ) async throws -> AsyncThrowingStream<Value, any Error> {
        var request = try Self.request("GET", route)
        if let lastEventID { request.setValue(lastEventID, forHTTPHeaderField: "Last-Event-ID") }
        let events: EventStream
        do {
            events = try await streams.open(request)
        } catch {
            throw Self.failure(error)
        }
        return AsyncThrowingStream { continuation in
            let reader = Task {
                do {
                    for try await event in events {
                        if event.name == "closed" { break }
                        if let value = try read(event) { continuation.yield(value) }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: Self.failure(error))
                }
            }
            continuation.onTermination = { _ in reader.cancel() }
        }
    }

    private func send(_ method: String, _ route: String, body: Data? = nil) async throws -> Data {
        var request = try Self.request(method, route)
        request.httpBody = body
        if body != nil { request.setValue("application/json", forHTTPHeaderField: "Content-Type") }
        let answer: (status: Int, body: Data)
        do {
            answer = try await requests.send(request)
        } catch {
            throw Self.failure(error)
        }
        guard (200..<300).contains(answer.status) else {
            throw Self.failure(status: answer.status, code: ServerProblem(body: answer.body).code)
        }
        return answer.body
    }

    private static func request(_ method: String, _ route: String) throws -> URLRequest {
        guard let url = URL(string: "\(path)/\(route)") else { throw RelayFailure.refused(code: "bad_url") }
        var request = URLRequest(url: url, timeoutInterval: 30)
        request.httpMethod = method
        return request
    }

    private static func failure(_ error: any Error) -> any Error {
        switch error {
        case is CancellationError, is RelayFailure: error
        case EventStreamError.status(let status, let code), ChatFailure.refused(let status, let code):
            failure(status: status, code: code)
        default: RelayFailure.unreachable
        }
    }

    static func failure(status: Int, code: String?) -> RelayFailure {
        switch code {
        case "remote.not_paired": .removed
        case "ai_consent.required": .noConsent
        case "remote.offline", "remote.phone_control_off", "remote.computer_signed_out": .offline
        case "remote.cursor_expired": .eventExpired
        default:
            switch status {
            case 429: .limit
            case 500...: .unreachable
            default: .refused(code: code ?? "http.\(status)")
            }
        }
    }
}

/// The route through the server.
private struct ComputerRoute: RemoteRoute {
    let server: RemoteControlServer
    let computerID: String

    func events(after lastEventID: String?) async throws -> AsyncThrowingStream<RelayFrame, any Error> {
        try await server.frames(of: computerID, after: lastEventID)
    }

    func post(_ batch: [Data]) async throws {
        do {
            try await server.post(batch.map { String(decoding: $0, as: UTF8.self) }, to: computerID)
        } catch RelayFailure.unreachable {
            // The batch can be at the computer, so this is not a refusal.
            throw URLError(.networkConnectionLost)
        }
    }
}
