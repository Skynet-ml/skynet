#if DEVELOPMENT
import SwiftUI

/// Opens the measurement screen. Only development builds have it.
struct MeasurementButton: View {
    @State private var model: MeasurementModel?

    var body: some View {
        Button("Measure the chat list") { model = MeasurementModel() }
            .buttonStyle(.borderedProminent)
            .fullScreenCover(item: $model) { MeasurementView(model: $0) }
    }
}

private let streamRowID = -1

/// The SwiftUI list variant. A UIKit variant comes only if this one fails a limit (SKY-1703).
struct MeasurementView: View {
    let model: MeasurementModel

    var body: some View {
        VStack(spacing: 0) {
            MeasurementPanel(model: model)
            Divider()
            ScrollViewReader { proxy in
                List {
                    ForEach(model.messages) { MessageRow(message: $0) }
                        .listRowSeparator(.hidden)
                    StreamRow(model: model) { proxy.scrollTo(streamRowID, anchor: .bottom) }
                        .id(streamRowID)
                        .listRowSeparator(.hidden)
                }
                .listStyle(.plain)
                .onScrollPhaseChange { _, phase in model.scrollChanged(isScrolling: phase.isScrolling) }
                .onAppear { proxy.scrollTo(streamRowID, anchor: .bottom) }
            }
        }
        .onAppear { model.start() }
        .onDisappear { model.stop() }
    }
}

/// Only this row reads the streamed text, so the other rows do not update.
private struct StreamRow: View {
    let model: MeasurementModel
    let onGrow: () -> Void

    var body: some View {
        MarkdownView(text: model.streamedText)
            .onAppear { model.lastRowAppeared() }
            .onChange(of: model.streamedText) { onGrow() }
    }
}

private struct MessageRow: View {
    let message: MeasurementFixture.Message

    var body: some View {
        switch message.role {
        case .user:
            Text(message.text)
                .padding(12)
                .background(.quaternary, in: .rect(cornerRadius: 16))
                .frame(maxWidth: .infinity, alignment: .trailing)
        case .tool:
            Label(message.text, systemImage: "wrench.and.screwdriver")
                .font(.footnote.monospaced())
                .foregroundStyle(.secondary)
        case .assistant:
            MarkdownView(text: message.text)
        }
    }
}

private struct MarkdownView: View {
    let text: String

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(Array(MarkdownBlock.split(text).enumerated()), id: \.offset) { BlockView(block: $0.element) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// SwiftUI skips this view when its block did not change, so only the last block parses again.
private struct BlockView: View {
    let block: MarkdownBlock

    var body: some View {
        switch block {
        case .heading(let text):
            Text(text).font(.headline)
        case .paragraph(let text):
            Text(inline(text))
        case .code(let text):
            ScrollView(.horizontal) {
                Text(text).font(.footnote.monospaced()).padding(12)
            }
            .background(.quaternary, in: .rect(cornerRadius: 8))
            .environment(\.layoutDirection, .leftToRight)
        }
    }

    private func inline(_ text: String) -> AttributedString {
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        return (try? AttributedString(markdown: text, options: options)) ?? AttributedString(text)
    }
}

/// The four numbers, for the owner to copy into the pull request.
private struct MeasurementPanel: View {
    let model: MeasurementModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            #if DEBUG
            Text("Debug build: these numbers do not count. Use the Skynet-Measure scheme.").foregroundStyle(.red)
            #endif
            if ProcessInfo.processInfo.isLowPowerModeEnabled {
                Text("Low Power Mode is on: the scroll number does not count.").foregroundStyle(.red)
            }
            row("Open, less than 1 s", model.openSeconds.map {
                (String(format: "%.2f s", $0), MeasurementLimits.passesOpen(seconds: $0))
            })
            row("Longest hang, 250 ms or less", model.longestHang.map {
                (String(format: "%.0f ms", $0 * 1000), MeasurementLimits.passesHang(seconds: $0))
            })
            row("Scroll, near \(model.displayRate) fps", model.scrollRate.map {
                (String(format: "%.0f fps", $0),
                 MeasurementLimits.passesScroll(framesPerSecond: $0, displayRate: model.displayRate))
            })
            row("Memory growth, less than 20 MB", model.memoryGrowth.map {
                (String(format: "%.1f MB", Double($0) / 1_000_000), MeasurementLimits.passesMemory(growth: $0))
            })
            if let failure = model.failure { Text(failure).foregroundStyle(.red) }
            HStack {
                Button(model.isRunning ? "Replays run…" : "Run \(MeasurementLimits.replays) replays") {
                    model.runReplays()
                }
                .disabled(model.isRunning)
                Spacer()
                Button("Close") { dismiss() }
            }
            .buttonStyle(.bordered)
        }
        .font(.footnote)
        .padding()
    }

    private func row(_ name: String, _ result: (value: String, passes: Bool)?) -> some View {
        HStack {
            Text(name)
            Spacer()
            if let result {
                Text(result.value).monospacedDigit()
                Text(result.passes ? "pass" : "FAIL").foregroundStyle(result.passes ? .green : .red)
            } else {
                Text("not measured").foregroundStyle(.secondary)
            }
        }
    }
}
#endif
