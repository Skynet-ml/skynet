#if DEVELOPMENT
import Foundation

/// A synthetic chat. The same code always gives the same text; it holds no user data.
struct MeasurementFixture {
    struct Message: Identifiable, Equatable, Sendable {
        enum Role: Equatable, Sendable { case user, tool, assistant }
        let id: Int
        let role: Role
        let text: String
    }

    let messages: [Message]
    /// The answer that streams after the messages.
    let answer: String

    init() {
        var random = SplitMix64(state: 1703)
        messages = (0..<300).map { id in
            switch id % 3 {
            case 0: Message(id: id, role: .user, text: Self.sentences(2, &random))
            case 1: Message(id: id, role: .tool, text: "read_file src/module_\(id).py")
            default: Message(id: id, role: .assistant, text: Self.markdown(sections: 1 + id % 4, &random))
            }
        }
        answer = Self.markdown(sections: 6, &random)
    }

    private static func markdown(sections: Int, _ random: inout SplitMix64) -> String {
        (1...sections).map { section in
            """
            ## Step \(section): \(words(3, &random))

            \(sentences(4, &random)) See **\(words(2, &random))** and `run_\(section)()`.

            - \(sentences(1, &random))
            - *\(words(4, &random))*
            - [\(words(2, &random))](https://example.com/\(section))

            ```python
            def run_\(section)(items: list[int]) -> int:
                # \(words(6, &random))
                total = sum(item * \(section) for item in items)

                return total
            ```

            זהו טקסט לדוגמה בעברית, עם `code` ומספר \(section).
            """
        }.joined(separator: "\n\n")
    }

    private static func sentences(_ count: Int, _ random: inout SplitMix64) -> String {
        (0..<count).map { _ in words(12, &random) + "." }.joined(separator: " ")
    }

    private static func words(_ count: Int, _ random: inout SplitMix64) -> String {
        (0..<count).map { _ in vocabulary[Int(random.next() % UInt64(vocabulary.count))] }.joined(separator: " ")
    }

    private static let vocabulary = [
        "agent", "branch", "budget", "cache", "candidate", "engine", "file", "function", "metric", "model",
        "parser", "prompt", "repository", "result", "run", "sandbox", "score", "step", "stream", "test",
        "checks", "compares", "finds", "improves", "measures", "reads", "writes", "the", "a", "faster",
    ]
}

/// `SystemRandomNumberGenerator` takes no seed.
private struct SplitMix64 {
    var state: UInt64

    mutating func next() -> UInt64 {
        state &+= 0x9E37_79B9_7F4A_7C15
        var value = state
        value = (value ^ (value >> 30)) &* 0xBF58_476D_1CE4_E5B9
        value = (value ^ (value >> 27)) &* 0x94D0_49BB_1331_11EB
        return value ^ (value >> 31)
    }
}
#endif
