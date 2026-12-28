import Foundation
import SkynetCore

/// The answers that the person picks or types for one question card.
struct ComputerQuestionAnswers: Equatable {
    private(set) var picked: [String: [String]] = [:]
    /// The typed text by question id. It goes in place of a picked option, or together with the
    /// options when a question allows several.
    var typed: [String: String] = [:]

    mutating func toggle(_ label: String, in item: ComputerChatQuestion.Item) {
        var labels = picked[item.id] ?? []
        if item.allowsSeveral {
            if let index = labels.firstIndex(of: label) { labels.remove(at: index) } else { labels.append(label) }
        } else {
            labels = isPicked(label, in: item) ? [] : [label]
            typed[item.id] = nil
        }
        picked[item.id] = labels
    }

    func isPicked(_ label: String, in item: ComputerChatQuestion.Item) -> Bool {
        let isReplaced = !item.allowsSeveral && !typedText(item).isEmpty
        return !isReplaced && picked[item.id]?.contains(label) == true
    }

    /// Nothing until each question has an answer.
    func complete(for question: ComputerChatQuestion) -> [String: [String]]? {
        // The buttons of a confirmation are its only answers.
        guard question.canBeAnswered, !question.isConfirmation else { return nil }
        var answers: [String: [String]] = [:]
        for item in question.items {
            let answer = answer(to: item)
            if !answer.isEmpty {
                answers[item.id] = answer
            } else if !item.isOptional {
                return nil
            }
        }
        return answers
    }

    /// All that the person typed.
    var typedText: String {
        typed.sorted { $0.key < $1.key }.map { $0.value.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }.joined(separator: "\n")
    }

    private func answer(to item: ComputerChatQuestion.Item) -> [String] {
        let text = typedText(item)
        let labels = picked[item.id] ?? []
        if text.isEmpty { return labels }
        return item.allowsSeveral ? labels + [text] : [text]
    }

    private func typedText(_ item: ComputerChatQuestion.Item) -> String {
        (typed[item.id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
