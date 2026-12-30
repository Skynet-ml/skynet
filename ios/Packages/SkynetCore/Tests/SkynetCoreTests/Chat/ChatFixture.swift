import Foundation
import Testing

@testable import SkynetCore

/// A recorded stream of `contracts/chat-stream/fixtures` with the transcript that it must give.
struct ChatFixture: Sendable, CustomTestStringConvertible {
    struct Checkpoint: Sendable {
        var afterEvents: Int
        var transcript: ChatJSON
    }

    var name: String
    var events: [ServerSentEvent]
    var userMessage: String
    var stopAfter: Int?
    var checkpoints: [Checkpoint]
    var transcript: ChatJSON

    var testDescription: String { name }

    static let all: [ChatFixture] = {
        let folder = (0..<7).reduce(URL(filePath: #filePath)) { url, _ in url.deletingLastPathComponent() }
            .appending(path: "contracts/chat-stream/fixtures")
        let files = try! FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
        return files.filter { $0.pathExtension == "sse" }.map(\.lastPathComponent).sorted().map { file in
            try! ChatFixture(name: String(file.dropLast(4)), in: folder)
        }
    }()

    static func named(_ name: String) -> ChatFixture { all.first { $0.name == name }! }

    private init(name: String, in folder: URL) throws {
        self.name = name
        let stream = try String(contentsOf: folder.appending(path: "\(name).sse"), encoding: .utf8)
        var parser = ServerSentEventParser()
        events = try parser.append(stream.utf8)
        let file = try Data(contentsOf: folder.appending(path: "\(name).expected.json"))
        let expected = try JSONDecoder().decode(ChatJSON.self, from: file).object!
        userMessage = expected["user_message"]!.string!
        stopAfter = expected["stop_after"]?.int
        checkpoints = (expected["checkpoints"]?.array ?? []).map {
            Checkpoint(afterEvents: $0.object!["after_events"]!.int!, transcript: $0.object!["transcript"]!)
        }
        transcript = expected["transcript"]!
    }

    /// The events that a client applies, by the id rules of `contracts/README.md`: each number once, and an
    /// event with no id goes with the event before it.
    var log: [ServerSentEvent] {
        var last = 0
        var previous = ""
        var isNew = true
        return events.filter { event in
            // The parser repeats the last id for an event that has none.
            if event.lastEventID != previous, let number = event.number {
                isNew = number > last
                last = max(last, number)
            }
            previous = event.lastEventID
            return isNew
        }
    }

    /// Without ids, a client cannot join the turn again.
    var hasIDs: Bool { events.allSatisfy { $0.number != nil } }
}

extension ServerSentEvent {
    /// The number of an id `<number>` or `<log id>:<number>`.
    var number: Int? { lastEventID.split(separator: ":").last.flatMap { Int($0) } }
}

extension ChatFrame {
    init?(_ event: ServerSentEvent) {
        self.init(id: event.number, event: event.name, data: event.data)
    }
}

extension ChatTranscript {
    /// The transcript in the neutral form of `contracts/README.md`.
    var neutral: ChatJSON {
        .compact([
            "state": .string(state.rawValue), "error_code": .text(errorCode),
            "error_message": errorCode == nil ? .text(errorMessage) : .null,
            "conversation": conversationID.map { .compact(["id": .string($0), "title": .string(title)]) } ?? .null,
            "messages": .array(messages.map(\.neutral)), "approvals": .array(approvals.map(\.neutral)),
            "questions": .array(inputs.map(\.neutral)),
            "compacting": compacting.map {
                .compact([
                    "reason": .string($0.isManual ? "manual" : "threshold"),
                    "summarized_turns": .count($0.summarizedTurns),
                ])
            } ?? .null,
            "context": context.map {
                .compact([
                    "used_tokens": .count($0.usedTokens), "context_window": .count($0.contextWindow),
                    "cost_usd": .amount($0.costUSD),
                ])
            } ?? .null,
            "goal": goal.map {
                .compact(["objective": .string($0.objective), "status": .string($0.status)])
            } ?? .null,
            "suggestions": .array(suggestions.map(ChatJSON.string)),
        ])
    }
}

extension ChatJSON {
    static func text(_ value: String?) -> ChatJSON { value.map(ChatJSON.string) ?? .null }
    static func count(_ value: Int?) -> ChatJSON { value.map { .integer(Int64($0)) } ?? .null }
    static func amount(_ value: Double?) -> ChatJSON { value.map(ChatJSON.number) ?? .null }

    /// Leave out null, false, "", [] and {}.
    static func compact(_ fields: [String: ChatJSON]) -> ChatJSON {
        .object(
            fields.filter { _, value in
                switch value {
                case .null, .bool(false), .string(""): false
                case let .array(items): !items.isEmpty
                case let .object(items): !items.isEmpty
                default: true
                }
            })
    }
}

extension ChatMessage {
    fileprivate var neutral: ChatJSON {
        .compact([
            "role": .string(role.rawValue), "id": .count(id), "text": .string(text), "steer": .bool(isSteer),
            "compaction": compaction.map {
                .compact([
                    "summary": .string($0.summary), "reason": .string($0.reason),
                    "summarized_turns": .count($0.summarizedTurns), "tokens_before": .count($0.tokensBefore),
                    "tokens_after": .count($0.tokensAfter), "cents": .amount($0.cents),
                ])
            } ?? .null,
            "side_cents": sideCents > 0 ? .number(sideCents) : .null,
            "thinking": .array(thinking.filter { !$0.text.isEmpty }.map(\.neutral)),
            "narration": .array(narration.map(\.neutral)), "plan": .text(plan),
            "start_steps": .array(
                startSteps.map {
                    .compact([
                        "id": .string($0.id), "state": .string($0.state), "saved_copy": .bool($0.savedCopy),
                        "new": .bool($0.isNew), "problem": .text($0.problem),
                    ])
                }),
            "tools": .array(tools.map(\.neutral)),
            "todos": todos.map { todos in
                .compact([
                    "explanation": .string(todos.explanation), "cut_short": .bool(todos.cutShort),
                    "steps": .array(
                        todos.steps.map {
                            .compact([
                                "step": .string($0.step), "status": .string($0.status.rawValue),
                                "active_form": .text($0.activeForm),
                            ])
                        }),
                ])
            } ?? .null,
            "notices": .array(notices.map(\.neutral)), "model": .text(model), "served_model": .text(servedModel),
            "stats": stats.map {
                .compact([
                    "input_tokens": .count($0.inputTokens), "output_tokens": .count($0.outputTokens),
                    "cents": .amount($0.cents), "duration_ms": .count($0.durationMs),
                ])
            } ?? .null,
        ])
    }
}

extension ChatMessage.Part {
    fileprivate var neutral: ChatJSON {
        .compact(["text": .string(text), "after_tools": .count(afterTools), "summary": .text(summary)])
    }
}

extension ChatNotice {
    fileprivate var neutral: ChatJSON {
        .compact([
            "kind": .string(kind), "level": .string(level), "text": .string(message), "retry_in_s": .amount(retryIn),
            "limit": limit.map {
                .compact([
                    "provider": .string($0.provider), "account": .string($0.accountID),
                    "others": .array($0.otherIDs.map(ChatJSON.string)),
                    "resets_at": .amount($0.resetsAt?.timeIntervalSince1970),
                ])
            } ?? .null,
        ])
    }
}

extension ChatToolCall {
    fileprivate var neutral: ChatJSON {
        .compact([
            "id": status == .pending ? .null : .string(id), "tool": .string(tool), "status": .string(status.rawValue),
            "reason": .string(reason), "kind": .text(kind), "parent_id": .text(parentID),
            "arguments": .object(arguments), "output": .string(output), "result": result,
            "changes": .array(
                changes.map {
                    .compact([
                        "path": .string($0.path), "change": .string($0.change), "diff": .string($0.diff),
                        "old_path": .text($0.oldPath),
                    ])
                }),
            "exit_code": .count(exitCode),
            "media": .array(
                media.map {
                    .compact([
                        "id": .text($0.id), "name": .text($0.name), "kind": .string($0.kind),
                        "width": .count($0.width), "height": .count($0.height), "problem": .text($0.problem),
                    ])
                }),
            "start_failure": .text(startFailure), "waiting": .bool(isWaiting), "can_stop": .bool(canStop ?? false),
            "background": .bool(background),
            "background_end": backgroundEnd.map {
                .compact([
                    "end": .string($0.end), "reason": .text($0.reason), "exit_code": .count($0.exitCode),
                    "output": .text($0.output),
                ])
            } ?? .null,
            "transcript": .array(
                transcript.map {
                    .compact([
                        "kind": .string($0.kind.rawValue), "text": .string($0.text),
                        "after_tools": .count($0.afterTools),
                    ])
                }),
            "auto_review_denied": .bool(autoReviewDenied), "declined": .bool(declined),
        ])
    }
}

extension ChatApproval {
    fileprivate var neutral: ChatJSON {
        .compact([
            "id": .string(id), "tool": .string(tool), "arguments": .object(arguments),
            "exact_numbers": .object(exactNumbers.mapValues(ChatJSON.string)), "chat_rule": .bool(chatRule),
            "comment": .bool(takesComment), "auto_review_denied": .bool(autoReviewDenied), "kind": .text(kind),
            "title": .text(title), "detail": .text(detail), "reason": .text(reason), "once_only": .bool(onceOnly),
            "options": .array(options.map(ChatJSON.string)), "parent_id": .text(parentID),
        ])
    }
}

extension ChatInputRequest {
    fileprivate var neutral: ChatJSON {
        .compact([
            "request_id": .string(id), "expired": .bool(expired),
            "questions": .array(
                questions.map { question in
                    .compact([
                        "id": .string(question.id), "question": .string(question.question),
                        "header": .string(question.header), "multi_select": .bool(question.multiSelect),
                        "max_selections": .count(question.maxSelections),
                        "optional": .bool(question.optional),
                        "options": .array(
                            question.options.map {
                                .compact(["label": .string($0.label), "description": .string($0.description)])
                            }),
                    ])
                }),
        ])
    }
}
