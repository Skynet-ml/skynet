import Foundation

/// The encrypted session with a paired computer. The computer starts it with a hello.
public actor PairedRelaySession: RelaySession {
    /// The topic of the chat list. A chat has its id as its topic.
    public static let chatsTopic = "chats"

    private struct Kind: Decodable { let kind: String }

    private let computer: PairedComputer
    private let deviceKey: any RemoteKeySigner
    private let commandKey: any RemoteKeySigner
    private let makeHandshake: @Sendable () throws -> PhoneHandshake
    private var handshake: PhoneHandshake?
    private var session: RemoteSession?
    private var channel: RemoteChannel?

    public init(computer: PairedComputer, deviceKey: any RemoteKeySigner, commandKey: any RemoteKeySigner) {
        self.init(computer: computer, deviceKey: deviceKey, commandKey: commandKey) {
            try PhoneHandshake(computer: computer, deviceKey: deviceKey, commandKey: commandKey.publicKey)
        }
    }

    /// Only tests choose the one-time key.
    init(
        computer: PairedComputer, deviceKey: any RemoteKeySigner, commandKey: any RemoteKeySigner,
        makeHandshake: @escaping @Sendable () throws -> PhoneHandshake
    ) {
        self.computer = computer
        self.deviceKey = deviceKey
        self.commandKey = commandKey
        self.makeHandshake = makeHandshake
    }

    public func seal(_ command: RemoteCommand) async throws -> Data {
        guard let channel else { throw RelayFailure.sessionEnded }
        do {
            return Data(try await channel.send(command).utf8)
        } catch let error as RemoteControlError {
            throw RelayFailure(error)
        } catch {
            // The key said no: the person did not unlock it.
            throw RelayFailure.locked
        }
    }

    public func open(_ body: Data) async throws -> [RelayMessage] {
        let text = String(decoding: body, as: UTF8.self)
        do {
            switch try JSONDecoder().decode(Kind.self, from: body).kind {
            case "session.hello":
                await close()
                let handshake = try makeHandshake()
                self.handshake = handshake
                return [.hello(answer: Data(try await handshake.answer(to: text).utf8))]
            case "session.finish":
                guard let handshake else { return [] }
                self.handshake = nil
                let session = try await finish(handshake, with: text)
                self.session = session
                channel = RemoteChannel(
                    session: session, computer: computer, deviceKey: deviceKey, commandKey: commandKey)
                return []
            default:
                guard let incoming = try await channel?.receive(text) else { return [] }
                return try messages(of: incoming)
            }
        } catch RemoteControlError.wrongSession {
            return []
        } catch let error as RemoteControlError {
            throw RelayFailure(error)
        } catch is DecodingError {
            throw RelayFailure.badEvent
        }
    }

    public nonisolated func end() {
        Task { await close() }
    }

    private func close() async {
        let old = session
        handshake = nil
        session = nil
        channel = nil
        await old?.close()
    }

    private func finish(_ handshake: PhoneHandshake, with text: String) async throws -> RemoteSession {
        do {
            return try await handshake.finish(with: text)
        } catch RemoteControlError.badSignature {
            // Another computer answers with the name of the paired one.
            throw RelayFailure.keyChanged
        }
    }

    private func messages(of incoming: RemoteIncoming) throws -> [RelayMessage] {
        switch incoming {
        case .ready(let limits, _, _):
            return [.limits(limits), .ready]
        case .result(let result):
            if let error = result.error {
                return [.refusal(commandID: result.commandID, failure: RelayFailure(error, reason: result.reason))]
            }
            var messages: [RelayMessage] = []
            if [RemoteCommandType.chatsFollowList, .chatsFollow].map(\.rawValue).contains(result.type),
                let snapshot = try object(result.body)["snapshot"]
            {
                messages.append(try self.snapshot(snapshot))
            }
            return messages + [.answer(commandID: result.commandID, body: result.body)]
        case .events(let events, let json):
            guard let objects = try object(json)["events"] as? [[String: Any]], objects.count == events.count else {
                throw RemoteControlError.malformed
            }
            return try zip(events, objects).compactMap { event, object in
                if let limits = event.limits { return .limits(limits) }
                if let snapshot = object["snapshot"] { return try self.snapshot(snapshot) }
                guard let topic = event.type.hasPrefix("list.") ? Self.chatsTopic : event.chatID else { return nil }
                return .event(
                    topic: topic, id: event.eventID, body: try JSONSerialization.data(withJSONObject: object))
            }
        }
    }

    /// The content of the chat list, or of one chat.
    private func snapshot(_ value: Any) throws -> RelayMessage {
        guard let object = value as? [String: Any] else { throw RemoteControlError.malformed }
        let chat = object["chat"] as? [String: Any]
        return .snapshot(
            topic: chat?["chat_id"] as? String ?? Self.chatsTopic, lastEventID: object["last_event_id"] as? String,
            body: try JSONSerialization.data(withJSONObject: object))
    }

    private func object(_ json: Data) throws -> [String: Any] {
        guard let object = try? JSONSerialization.jsonObject(with: json) as? [String: Any] else {
            throw RemoteControlError.malformed
        }
        return object
    }
}
