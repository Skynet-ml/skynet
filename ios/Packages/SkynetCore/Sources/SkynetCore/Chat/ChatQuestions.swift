import Foundation

/// The questions that the agent's `ask_user` call shows at the end of a turn.
///
/// A cloud chat has no other kind of question: the live route `/generalist-agent/input` works only in the desktop
/// app, for a command line agent. So the answers always go as the next message.
public struct ChatAskedQuestions: Sendable, Equatable, Identifiable {
    public struct Option: Sendable, Equatable {
        public var label: String
        public var description: String
        /// An HTML fragment that shows the option.
        public var preview: String?
    }

    public struct Question: Sendable, Equatable {
        public var question: String
        public var header: String
        public var options: [Option]
        public var multiSelect: Bool
    }

    static let tool = "ask_user"

    /// The id of the call. The live copy and the stored copy of the chat have the same one.
    public let id: String
    public let title: String
    public let questions: [Question]

    init?(_ message: ChatMessage) {
        guard message.role == .assistant,
            let call = message.tools.last(where: { $0.tool == Self.tool && $0.status == .done }),
            let result = call.result.object
        else { return nil }
        // An old result is one question with no list around it.
        questions = (result["questions"]?.array ?? [call.result]).compactMap(Self.question)
        guard !questions.isEmpty else { return nil }
        id = call.id
        title = Self.text(result["title"])
    }

    private static func question(_ json: ChatJSON) -> Question? {
        guard let object = json.object else { return nil }
        let options = (object["options"]?.array ?? []).compactMap { json -> Option? in
            let label = text(json.object?["label"]), preview = text(json.object?["preview"])
            guard !label.isEmpty else { return nil }
            return Option(
                label: label, description: text(json.object?["description"]), preview: preview.isEmpty ? nil : preview)
        }
        guard options.count > 1 else { return nil }
        return Question(
            question: text(object["question"]), header: text(object["header"]), options: options,
            multiSelect: object["multiSelect"]?.bool ?? false)
    }

    private static func text(_ json: ChatJSON?) -> String {
        (json?.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

/// The question card: the questions and what the person picked so far.
public struct ChatQuestionCard: Sendable, Equatable, Identifiable {
    public struct Answer: Sendable, Equatable {
        public var picks: Set<String> = []
        /// The person's own words.
        public var other = ""
    }

    public let asked: ChatAskedQuestions
    public internal(set) var answers: [Answer]

    public var id: String { asked.id }

    init(_ asked: ChatAskedQuestions) {
        self.asked = asked
        answers = asked.questions.map { _ in Answer() }
    }

    /// The picks in the order of the options, then the person's own words.
    public func values(_ index: Int) -> [String] {
        let answer = answers[index]
        let other = answer.other.trimmingCharacters(in: .whitespacesAndNewlines)
        let picks = asked.questions[index].options.map(\.label).filter(answer.picks.contains)
        return other.isEmpty ? picks : picks + [other]
    }

    public var hasAnswer: Bool { answers.indices.contains { !values($0).isEmpty } }
    public var isComplete: Bool { answers.indices.allSatisfy { !values($0).isEmpty } }

    /// A question with one answer takes only this option. Another one switches it on or off.
    mutating func pick(_ label: String, question index: Int) {
        guard answers.indices.contains(index), asked.questions[index].options.contains(where: { $0.label == label })
        else { return }
        if !asked.questions[index].multiSelect {
            answers[index] = Answer(picks: [label])
        } else if answers[index].picks.remove(label) == nil {
            answers[index].picks.insert(label)
        }
    }

    mutating func write(_ text: String, question index: Int) {
        guard answers.indices.contains(index) else { return }
        // As on the web: the own words of a question with one answer take the place of the pick.
        if !asked.questions[index].multiSelect, !text.isEmpty { answers[index].picks = [] }
        answers[index].other = text
    }

    // The words that the web sends; the agent and the web's transcript read them.
    static let declined = "User declined to answer questions"

    /// The message with the answers so far, and then `typed`.
    func message(typed: String) -> ChatWrittenText {
        guard hasAnswer else { return ChatWrittenText(typed) }
        var message = ChatWrittenText("User has answered your questions: ")
        var isFirst = true
        for (index, question) in asked.questions.enumerated() {
            let values = values(index)
            guard !values.isEmpty else { continue }
            message.add(isFirst ? "\"" : ", \"")
            isFirst = false
            message.addAgentText(question.question)
            message.add("\"=\"")
            for (place, value) in values.enumerated() {
                if place > 0 { message.add(", ") }
                if question.options.contains(where: { $0.label == value }) {
                    message.addAgentText(value)
                } else {
                    message.add(value)
                }
            }
            message.add("\"")
        }
        message.add(". You can now continue with the user's answers in mind.")
        if !typed.isEmpty { message.add("\n\n" + typed) }
        return message
    }
}
