#if canImport(SwiftUI)
import SwiftUI

/// The Git panel of a computer chat. Show it only while `git.isAllowed` is true.
///
/// `diff` shows the diff of one file. The app passes the diff view of the changes panel.
struct ComputerGitPanel<Diff: View>: View {
    let git: ComputerGit
    @ViewBuilder let diff: (String) -> Diff

    @State private var sheet: Sheet?

    private enum Sheet: Identifiable {
        case commit, branches, pullRequest

        var id: Self { self }
    }

    var body: some View {
        List {
            if !git.isAllowed {
                ComputerGitProblemText(problem: .notAllowed)
            }
            if let problem = git.statusProblem, !git.isWriting {
                ComputerGitTryAgainRow(problem: problem) { await git.load() }
            }
            ComputerGitStepsSection(git: git)
            if let status = git.status {
                statusSection(status)
                writeSection(status)
                pullRequestSection
            } else if git.isAllowed, git.statusProblem == nil {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .navigationTitle("mobile.computer_git.title")
        .task(id: git.isAllowed) { await git.load() }
        .refreshable { await git.load() }
        // A question must not come back later with an old state of the folder.
        .onDisappear { git.cancel() }
        .onChange(of: git.isAllowed) { _, isAllowed in if !isAllowed { sheet = nil } }
        // The open sheet shows the question itself, because this view can show one sheet at a time.
        .computerGitQuestion(git, isActive: sheet == nil)
        .sheet(item: $sheet) { sheet in
            NavigationStack {
                Group {
                    switch sheet {
                    case .commit: ComputerGitCommitSheet(git: git, diff: diff)
                    case .branches: ComputerGitBranchesSheet(git: git)
                    case .pullRequest: ComputerGitPullRequestSheet(git: git)
                    }
                }
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("mobile.computer_git.close") { self.sheet = nil }
                    }
                }
            }
            .computerGitQuestion(git, isActive: true)
        }
    }

    private func statusSection(_ status: ComputerGitStatus) -> some View {
        Section {
            Button { sheet = .branches } label: {
                LabeledContent("mobile.computer_git.branch") { ComputerGitBranchText(branch: status.branch) }
            }
            if let ahead = status.ahead, let behind = status.behind {
                LabeledContent("mobile.computer_git.ahead", value: ahead, format: .number)
                LabeledContent("mobile.computer_git.behind", value: behind, format: .number)
            } else if status.branch != nil {
                Text("mobile.computer_git.not_on_remote").foregroundStyle(.secondary)
            }
            LabeledContent("mobile.computer_git.changed_files", value: status.files.count, format: .number)
        }
    }

    private func writeSection(_ status: ComputerGitStatus) -> some View {
        Section {
            Button("mobile.computer_git.action.commit") { sheet = .commit }
                .disabled(git.isWriting || git.writeProblem != nil || status.files.isEmpty)
            Button("mobile.computer_git.action.push") { git.askToPush() }.disabled(!git.canPush)
            Button("mobile.computer_git.action.pull") { git.askToPull() }.disabled(!git.canPull)
        } footer: {
            if let problem = git.writeProblem {
                ComputerGitProblemText(problem: problem)
            } else if let problem = git.pushProblem, problem != .nothingToPush {
                ComputerGitProblemText(problem: problem)
            }
        }
    }

    @ViewBuilder private var pullRequestSection: some View {
        Section("mobile.computer_git.pull_request") {
            if let problem = git.pullRequestProblem {
                ComputerGitTryAgainRow(problem: problem) { await git.load() }
            }
            if let pullRequest = git.pullRequest {
                ComputerGitPullRequestRows(pullRequest: pullRequest)
            }
            if git.pullRequest?.state != .open {
                Button("mobile.computer_git.action.open_pull_request") { sheet = .pullRequest }
                    .disabled(git.isWriting || git.pullRequestBlock != nil)
                if git.writeProblem == nil, let problem = git.pullRequestBlock {
                    ComputerGitProblemText(problem: problem).font(.footnote).foregroundStyle(.secondary)
                }
            }
        }
    }
}

struct ComputerGitPullRequestRows: View {
    let pullRequest: ComputerGitPullRequest

    var body: some View {
        VStack(alignment: .leading) {
            Text(verbatim: ComputerGitText.name(pullRequest.title))
            HStack {
                Text(verbatim: ComputerGitText.code("#\(pullRequest.number)"))
                Text(LocalizedStringKey(pullRequest.state.textKey))
                if pullRequest.isDraft { Text("mobile.computer_git.pull_request.draft") }
            }
            .font(.footnote).foregroundStyle(.secondary)
        }
        .accessibilityElement(children: .combine)
        if let link = pullRequest.link {
            Link("mobile.computer_git.pull_request.link", destination: link)
        }
        if pullRequest.checks.isEmpty {
            Text("mobile.computer_git.no_checks").foregroundStyle(.secondary)
        }
        ForEach(Array(pullRequest.checks.enumerated()), id: \.offset) { _, check in
            LabeledContent {
                Text(LocalizedStringKey(check.state.textKey))
                    .foregroundStyle(check.state == .failed ? AnyShapeStyle(.red) : AnyShapeStyle(.secondary))
            } label: {
                Text(verbatim: ComputerGitText.name(check.name))
            }
        }
    }
}
#endif
