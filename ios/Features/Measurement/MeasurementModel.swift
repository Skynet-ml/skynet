#if DEVELOPMENT
import Foundation
import Observation
import QuartzCore
import SkynetCore
import SkynetUI
import UIKit
import os

@MainActor @Observable
final class MeasurementModel: Identifiable {
    let messages: [MeasurementFixture.Message]
    let displayRate: Int
    private(set) var streamed: MarkdownDocument
    /// Grows with each part of the text, so the list can follow it.
    private(set) var streamedParts = 0
    private(set) var isRunning = false
    private(set) var failure: String?

    private(set) var openSeconds: Double?
    private(set) var longestHang: Double?
    private(set) var scrollRate: Double?
    private(set) var memoryGrowth: Int?

    @ObservationIgnored private let answer: String
    @ObservationIgnored private let openedAt: Double
    @ObservationIgnored private var isLastRowVisible = false
    @ObservationIgnored private var isScrolling = false
    @ObservationIgnored private var streamFrames = FrameLog()
    @ObservationIgnored private var scrollFrames = FrameLog()
    @ObservationIgnored private var ticker: FrameTicker?
    @ObservationIgnored private var replayTask: Task<Void, Never>?

    /// Create the model in the tap that opens the screen: the open time starts here.
    init() {
        openedAt = CACurrentMediaTime()
        let fixture = MeasurementFixture()
        messages = fixture.messages
        answer = fixture.answer
        streamed = MarkdownDocument(fixture.answer)
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        displayRate = scenes.first?.screen.maximumFramesPerSecond ?? 60
    }

    func start() {
        guard ticker == nil else { return }
        ticker = FrameTicker(displayRate: displayRate) { [weak self] in self?.frame(at: $0) }
    }

    func stop() {
        ticker?.invalidate()
        ticker = nil
        replayTask?.cancel()
    }

    func lastRowAppeared() {
        isLastRowVisible = true
    }

    func scrollChanged(isScrolling: Bool) {
        self.isScrolling = isScrolling
        scrollFrames.pause()
        if !isScrolling { scrollRate = scrollFrames.framesPerSecond }
    }

    func runReplays() {
        guard !isRunning else { return }
        isRunning = true
        failure = nil
        streamFrames = FrameLog()
        scrollFrames.pause()
        replayTask = Task {
            do {
                try await replay()
            } catch {
                failure = String(describing: error)
            }
            isRunning = false
        }
    }

    private func replay() async throws {
        let connection = ReplayConnection(answer: answer)
        let request = URLRequest(url: AppConfiguration.current.apiBaseURL)
        var availableAfterFirst = 0
        for replay in 1...MeasurementLimits.replays {
            streamed = MarkdownDocument()
            for try await event in try await connection.open(request) {
                streamed.append(try JSONDecoder().decode(ReplayConnection.Patch.self, from: Data(event.data.utf8)).chunk)
                streamedParts += 1
            }
            streamed.finish()
            try await Task.sleep(for: .seconds(1))
            if replay == 1 { availableAfterFirst = os_proc_available_memory() }
        }
        longestHang = streamFrames.longestGap
        // The simulator has no memory limit and reports 0.
        if availableAfterFirst > 0 { memoryGrowth = availableAfterFirst - os_proc_available_memory() }
    }

    private func frame(at time: Double) {
        if openSeconds == nil, isLastRowVisible { openSeconds = time - openedAt }
        if isRunning {
            streamFrames.record(at: time)
        } else if isScrolling {
            scrollFrames.record(at: time)
        }
    }
}

/// Calls `onFrame` on the main thread for each display frame.
@MainActor
private final class FrameTicker: NSObject {
    private let onFrame: (Double) -> Void
    private var link: CADisplayLink?

    init(displayRate: Int, onFrame: @escaping (Double) -> Void) {
        self.onFrame = onFrame
        super.init()
        let link = CADisplayLink(target: self, selector: #selector(tick))
        let rate = Float(displayRate)
        link.preferredFrameRateRange = CAFrameRateRange(minimum: rate, maximum: rate, preferred: rate)
        link.add(to: .main, forMode: .common)
        self.link = link
    }

    /// The display link keeps its target alive until this call.
    func invalidate() {
        link?.invalidate()
        link = nil
    }

    @objc private func tick(_ link: CADisplayLink) {
        onFrame(CACurrentMediaTime())
    }
}
#endif
