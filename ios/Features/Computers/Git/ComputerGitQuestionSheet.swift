#if canImport(SwiftUI)
import SwiftUI

extension View {
    /// Shows the question of a write. Face ID comes after "Confirm", because its dialog has no room for the details.
    func computerGitQuestion(_ git: ComputerGit, isActive: Bool) -> some View {
        sheet(
            item: Binding(get: { isActive ? git.question : nil }, set: { if $0 == nil { git.cancel() } })
        ) { question in
            ComputerGitQuestionSheet(question: question, cancel: { git.cancel() }) { Task { await git.confirm() } }
        }
    }
}

private struct ComputerGitQuestionSheet: View {
    let question: ComputerGit.Question
    let cancel: () -> Void
    let confirm: () -> Void

    var body: some View {
        NavigationStack {
            List {
                ForEach(question.actions, id: \.self) { action in
                    Section { ComputerGitActionRows(action: action) }
                }
                Section {
                    LabeledContent("mobile.computer_git.computer") {
                        Text(verbatim: ComputerGitText.name(question.computerName))
                    }
                    LabeledContent("mobile.computer_git.folder") { ComputerGitCodeText(question.folderName) }
                    LabeledContent("mobile.computer_git.branch") {
                        ComputerGitBranchText(branch: question.seen.branch)
                    }
                    LabeledContent("mobile.computer_git.remote") {
                        if let remote = question.seen.remote {
                            ComputerGitCodeText(remote)
                        } else {
                            Text("mobile.computer_git.none")
                        }
                    }
                }
            }
            .navigationTitle("mobile.computer_git.question")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("mobile.computer_git.cancel", action: cancel)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("mobile.computer_git.confirm", action: confirm)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

private struct ComputerGitActionRows: View {
    let action: ComputerGitAction

    var body: some View {
        Text(LocalizedStringKey(action.textKey)).font(.headline)
        switch action {
        case .makeBranch(let name):
            LabeledContent("mobile.computer_git.new_branch") { ComputerGitCodeText(name) }
        case .switchBranch(let name):
            LabeledContent("mobile.computer_git.other_branch") { ComputerGitCodeText(name) }
        case .commit(let message, let files):
            ComputerGitMessageText(text: message)
            ForEach(files, id: \.path) { ComputerGitCodeText($0.path).font(.footnote) }
        case .pull, .push:
            EmptyView()
        case .openPullRequest(let title, let text, let base, let isDraft):
            ComputerGitMessageText(text: title)
            if !text.isEmpty { ComputerGitMessageText(text: text).font(.footnote) }
            LabeledContent("mobile.computer_git.pull_request.base") { ComputerGitCodeText(base) }
            if isDraft { Text("mobile.computer_git.pull_request.draft") }
        }
    }
}

/// The steps of the last write, and what the person can do after one that failed.
struct ComputerGitStepsSection: View {
    let git: ComputerGit

    var body: some View {
        if !git.steps.isEmpty {
            Section("mobile.computer_git.progress") {
                ForEach(git.steps, id: \.action) { step in
                    VStack(alignment: .leading) {
                        LabeledContent {
                            state(step.state)
                        } label: {
                            Text(LocalizedStringKey(step.action.textKey))
                        }
                        if case .failed(let problem) = step.state {
                            ComputerGitProblemText(problem: problem).font(.footnote)
                        }
                    }
                    .accessibilityElement(children: .combine)
                }
                if git.hasCommitWithoutPush { Text("mobile.computer_git.commit_exists") }
                if git.canPushAgain { Button("mobile.computer_git.push_again") { git.askToPush() } }
                if !git.isWriting { Button("mobile.computer_git.hide_result") { git.closeSteps() } }
            }
        }
    }

    @ViewBuilder private func state(_ state: ComputerGit.Step.State) -> some View {
        switch state {
        case .waiting: Text("mobile.computer_git.step.waiting")
        case .running: ProgressView().accessibilityLabel(Text("mobile.computer_git.step.running"))
        case .done: Label("mobile.computer_git.step.done", systemImage: "checkmark").foregroundStyle(.green)
        case .failed(.answerLost): Text("mobile.computer_git.step.not_known").foregroundStyle(.orange)
        case .failed: Text("mobile.computer_git.step.failed").foregroundStyle(.red)
        }
    }
}

struct ComputerGitProblemText: View {
    let problem: ComputerGitProblem

    var body: some View { Text(LocalizedStringKey(problem.textKey)) }
}

struct ComputerGitTryAgainRow: View {
    let problem: ComputerGitProblem
    let tryAgain: @MainActor () async -> Void

    var body: some View {
        VStack(alignment: .leading) {
            ComputerGitProblemText(problem: problem)
            Button("mobile.computer_git.try_again") { Task { await tryAgain() } }
                .buttonStyle(.borderless)
                .frame(minHeight: 44)
        }
    }
}

/// A branch, a path or an address.
struct ComputerGitCodeText: View {
    private let text: String

    init(_ text: String) { self.text = text }

    var body: some View { Text(verbatim: ComputerGitText.code(text)).font(.body.monospaced()) }
}

struct ComputerGitBranchText: View {
    let branch: String?

    var body: some View {
        if let branch {
            ComputerGitCodeText(branch)
        } else {
            Text("mobile.computer_git.none")
        }
    }
}

/// A message of the person.
private struct ComputerGitMessageText: View {
    let text: String

    var body: some View {
        Text(verbatim: text)
            .frame(maxWidth: .infinity, alignment: .leading)
            .computerGitDirection(of: text)
    }
}

extension View {
    /// Gives the view the direction of a text, or of the app when the text has no letters.
    func computerGitDirection(of text: String) -> some View {
        modifier(ComputerGitDirection(isRightToLeft: ComputerGitText.isRightToLeft(text)))
    }
}

private struct ComputerGitDirection: ViewModifier {
    let isRightToLeft: Bool?

    @Environment(\.layoutDirection) private var appDirection

    private var direction: LayoutDirection {
        isRightToLeft.map { $0 ? LayoutDirection.rightToLeft : .leftToRight } ?? appDirection
    }

    func body(content: Content) -> some View {
        content.environment(\.layoutDirection, direction)
    }
}
#endif
