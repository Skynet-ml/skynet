import SkynetCore
import SkynetUI
import SwiftUI

/// The files of the best version, read-only.
struct RunFilesPart: View {
    let run: RunDetail
    let files: RunPart<RunFiles>
    let opened: RunDetailModel.OpenedFile?
    let model: RunDetailModel
    @State private var isFileShown = false

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: SpacingTokens.sm) {
                switch run.best {
                case .none:
                    if let key = run.bestTextKey { SkynetText(Localized.text(key), color: ColorTokens.text2) }
                case .text(let text):
                    SkynetText(text)
                case .startingPoint, .changes:
                    list
                }
            }
            .padding(SpacingTokens.lg)
        }
        .refreshable { await model.loadFiles(again: true) }
        .task(id: run.best) { await model.loadFiles() }
        .skynetSheet(opened.map { runFileName($0.file.path) } ?? "", isPresented: $isFileShown) {
            if let opened {
                RunFileView(opened: opened, onRetry: { model.open(opened.file) }).id(opened.file.path)
            }
        }
    }

    @ViewBuilder private var list: some View {
        if let failure = files.failure {
            RunPartFailure(failure, textKey: failure.fileListTextKey) { Task { await model.loadFiles(again: true) } }
        }
        if let value = files.value {
            section("mobile.runs.best.files", value.changed)
            section("mobile.runs.files.unchanged", value.unchanged)
            if !value.isComplete, !files.isLoading, files.failure == nil {
                SkynetText(
                    Localized.text("mobile.runs.files.cut"), style: TypeTokens.caption, color: ColorTokens.text3)
            }
        }
        if files.isLoading { RunPartLoading() }
    }

    @ViewBuilder private func section(_ titleKey: String, _ files: [RunFiles.File]) -> some View {
        if !files.isEmpty {
            SkynetText(Localized.text(titleKey), style: TypeTokens.heading)
                .accessibilityAddTraits(.isHeader)
            ForEach(files) { file in
                SkynetListRow(
                    leftToRight(file.path), detail: file.change.map { Localized.text($0.kind.textKey) },
                    action: {
                        model.open(file)
                        isFileShown = true
                    })
            }
        }
    }
}

/// The text of one file.
private struct RunFileView: View {
    let opened: RunDetailModel.OpenedFile
    let onRetry: () -> Void
    @State private var code: CodeText?

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.lg) {
            SkynetText(leftToRight(opened.file.path), style: TypeTokens.code, color: ColorTokens.text2)
            if let failure = opened.content.failure {
                RunPartFailure(failure, textKey: failure.fileTextKey, onRetry: onRetry)
            } else if let key = opened.content.value?.textKey {
                SkynetText(Localized.text(key), color: ColorTokens.text2)
            } else if let code {
                CodeBlockView(code)
            } else {
                RunPartLoading()
            }
        }
        .task(id: opened) {
            code = nil
            guard case .text(let text)? = opened.content.value else { return }
            let read = await Self.read(opened.file, text)
            if !Task.isCancelled { code = read }
        }
    }

    /// Not on the main actor: a file can have 1 MB.
    private nonisolated static func read(_ file: RunFiles.File, _ text: String) async -> CodeText? {
        guard case .code(let code)? = MarkdownDocument(file.codeBlock(text)).blocks.first?.content else { return nil }
        return code
    }
}

/// The diff of one changed file.
struct RunDiffView: View {
    let change: RunFileChange
    @State private var file: DiffFile?

    var body: some View {
        // Not a `Group`: the task must not start again when the diff takes the place of the spinner.
        VStack {
            if let file { DiffFileView(file) } else { RunPartLoading() }
        }
        .task(id: change) {
            let read = await Self.read(change)
            if !Task.isCancelled { file = read }
        }
    }

    /// Not on the main actor, and one time for each change: a diff can be long.
    private nonisolated static func read(_ change: RunFileChange) async -> DiffFile? {
        UnifiedDiff(change.unifiedDiff).files.first
    }
}

/// Says why a part did not load. It offers another try only when that can help.
private struct RunPartFailure: View {
    let failure: RunFailure
    let textKey: String
    let onRetry: () -> Void

    init(_ failure: RunFailure, textKey: String, onRetry: @escaping () -> Void) {
        self.failure = failure
        self.textKey = textKey
        self.onRetry = onRetry
    }

    var body: some View {
        if failure.canRetry {
            SkynetBanner(
                Localized.text(textKey), kind: .warning,
                actionTitle: Localized.text("mobile.common.retry"), action: onRetry)
        } else {
            SkynetBanner(Localized.text(textKey))
        }
    }
}

private struct RunPartLoading: View {
    var body: some View {
        ProgressView()
            .accessibilityLabel(Localized.text("mobile.common.loading"))
            .frame(maxWidth: .infinity, minHeight: TouchTarget.minimum)
    }
}

func runFileName(_ path: String) -> String {
    leftToRight(path.split(separator: "/").last.map(String.init) ?? path)
}
