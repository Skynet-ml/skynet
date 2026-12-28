/// Tells a model if an answer is newer than the one on the screen, when two calls of the same load are open.
struct AnswerOrder {
    private var started = 0
    private var shown = 0

    /// Call it before the request, and keep the number.
    mutating func start() -> Int {
        started += 1
        return started
    }

    /// Call it when the answer arrives. False means that the answer of a later call is already on the screen.
    mutating func accepts(_ number: Int) -> Bool {
        guard number > shown else { return false }
        shown = number
        return true
    }
}
