#if DEVELOPMENT
/// The times of the display frames that the main thread handled.
struct FrameLog: Equatable, Sendable {
    private(set) var longestGap = 0.0
    private var previous: Double?
    private var seconds = 0.0
    private var frames = 0

    mutating func record(at time: Double) {
        if let previous {
            longestGap = max(longestGap, time - previous)
            seconds += time - previous
            frames += 1
        }
        previous = time
    }

    /// The time until the next frame does not count.
    mutating func pause() {
        previous = nil
    }

    /// `nil` until there is one second of frames.
    var framesPerSecond: Double? {
        seconds >= 1 ? Double(frames) / seconds : nil
    }
}

/// The pass rules of the four limits (SKY-1703).
enum MeasurementLimits {
    static let replays = 10

    static func passesOpen(seconds: Double) -> Bool { seconds < 1 }
    static func passesHang(seconds: Double) -> Bool { seconds <= 0.25 }
    /// "Near the display rate" is 90 percent here.
    static func passesScroll(framesPerSecond: Double, displayRate: Int) -> Bool {
        framesPerSecond >= 0.9 * Double(displayRate)
    }
    /// "Stable" is less than 20 MB of growth from the first replay to the last one here.
    static func passesMemory(growth: Int) -> Bool { growth < 20_000_000 }
}
#endif
