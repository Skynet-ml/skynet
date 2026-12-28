#if canImport(SwiftUI)
import SwiftUI

struct ComputerGitCommitSheet: View {
    @Bindable var git: ComputerGit
    let openFile: (@MainActor (String) -> Void)?

    @State private var openPath: String?

    var body: some View {
        Form {
            ComputerGitStepsSection(git: git)
            if let problem = git.writeProblem { ComputerGitProblemText(problem: problem) }
            if git.needsNewBranch {
                ComputerGitNewBranchSection(git: git, reason: "mobile.computer_git.new_branch.first")
            } else {
                Section {
                    ComputerGitMessageField(title: "mobile.computer_git.message", text: $git.message)
                } header: {
                    Text("mobile.computer_git.message")
                } footer: {
                    if let problem = git.messageProblem { ComputerGitProblemText(problem: problem) }
                }
                Section {
                    Button("mobile.computer_git.action.commit") { git.askToCommit(andPush: false) }
                        .disabled(!git.canCommit)
                    Button("mobile.computer_git.commit_and_push") { git.askToCommit(andPush: true) }
                        .disabled(!git.canCommitAndPush)
                } footer: {
                    if git.writeProblem == nil, let problem = git.pushAfterCommitProblem {
                        ComputerGitProblemText(problem: problem)
                    }
                }
            }
            Section("mobile.computer_git.changed_files") {
                if git.status?.files.isEmpty == true {
                    Text("mobile.computer_git.no_changes").foregroundStyle(.secondary)
                }
                if git.showsFilesLimit { Text("mobile.computer_git.files_limit").foregroundStyle(.secondary) }
                ForEach(git.status?.files ?? []) { file in fileRow(file) }
            }
        }
        .navigationTitle("mobile.computer_git.action.commit")
        .navigationDestination(item: $openPath) { ComputerGitDiffView(git: git, path: $0, openFile: openFile) }
        .task { await git.loadBranches() }
    }

    @ViewBuilder private func fileRow(_ file: ComputerGitFile) -> some View {
        if !file.canCommit {
            VStack(alignment: .leading) {
                fileName(file)
                Text(file.isPrivate ? "mobile.computer_git.private_file" : "mobile.computer_git.blocked_file")
                    .font(.footnote)
            }
            .foregroundStyle(.secondary)
            .accessibilityElement(children: .combine)
        } else {
            HStack {
                Button { openPath = file.path } label: {
                    fileName(file).frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                }
                .buttonStyle(.borderless)
                .accessibilityHint(Text("mobile.computer_git.show_diff"))
                Toggle(isOn: Binding(get: { git.isChosen(file) }, set: { git.choose(file, $0) })) {
                    Text(verbatim: ComputerText.path(file.path))
                }
                .labelsHidden()
                .disabled(git.isWriting)
            }
        }
    }

    private func fileName(_ file: ComputerGitFile) -> some View {
        VStack(alignment: .leading) {
            ComputerGitCodeText(file.path).truncationMode(.middle)
            if let oldPath = file.oldPath {
                LabeledContent("mobile.computer_git.old_name") {
                    ComputerGitCodeText(oldPath).truncationMode(.middle)
                }
                .font(.footnote)
            }
            Text(LocalizedStringKey(file.change.textKey)).font(.footnote).foregroundStyle(.secondary)
        }
        .lineLimit(1)
    }
}

struct ComputerGitBranchesSheet: View {
    @Bindable var git: ComputerGit

    var body: some View {
        List {
            ComputerGitStepsSection(git: git)
            if let problem = git.writeProblem { ComputerGitProblemText(problem: problem) }
            ComputerGitNewBranchSection(git: git, reason: nil)
            Section("mobile.computer_git.branches") {
                if let problem = git.branchesProblem {
                    ComputerGitTryAgainRow(problem: problem) { await git.loadBranches() }
                } else if git.branches == nil {
                    ProgressView().frame(maxWidth: .infinity)
                } else if git.foundBranches.isEmpty {
                    Text("mobile.computer_git.no_branches").foregroundStyle(.secondary)
                }
                ForEach(git.foundBranches, id: \.self) { branch in branchRow(branch) }
            }
        }
        .navigationTitle("mobile.computer_git.branches")
        .searchable(text: $git.branchSearch, prompt: Text("mobile.computer_git.search_branches"))
        .task { await git.loadBranches() }
        .refreshable { await git.loadBranches() }
    }

    private func branchRow(_ branch: String) -> some View {
        Button { git.askToSwitch(to: branch) } label: {
            HStack {
                ComputerGitCodeText(branch)
                Spacer()
                if branch == git.status?.branch {
                    Image(systemName: "checkmark").accessibilityLabel(Text("mobile.computer_git.present_branch"))
                }
            }
        }
        .disabled(!git.canSwitch(to: branch))
    }
}

struct ComputerGitPullRequestSheet: View {
    @Bindable var git: ComputerGit

    var body: some View {
        Form {
            ComputerGitStepsSection(git: git)
            if let pullRequest = git.pullRequest, pullRequest.state == .open {
                Section { ComputerGitPullRequestRows(pullRequest: pullRequest) }
            } else {
                Section {
                    ComputerGitMessageField(
                        title: "mobile.computer_git.pull_request.title", text: $git.pullRequestDraft.title)
                    ComputerGitMessageField(
                        title: "mobile.computer_git.pull_request.text", text: $git.pullRequestDraft.text)
                    LabeledContent("mobile.computer_git.pull_request.base") {
                        ComputerGitBranchField(
                            title: "mobile.computer_git.pull_request.base", name: $git.pullRequestBase)
                    }
                    Toggle("mobile.computer_git.pull_request.draft", isOn: $git.pullRequestDraft.isDraft)
                } footer: {
                    if let problem = git.pullRequestTextProblem { ComputerGitProblemText(problem: problem) }
                }
                Section {
                    Button("mobile.computer_git.action.open_pull_request") { git.askToOpenPullRequest() }
                        .disabled(!git.canOpenPullRequest)
                } footer: {
                    if let problem = git.pullRequestBlock { ComputerGitProblemText(problem: problem) }
                }
            }
        }
        .navigationTitle("mobile.computer_git.pull_request")
    }
}

private struct ComputerGitNewBranchSection: View {
    @Bindable var git: ComputerGit
    let reason: LocalizedStringKey?

    var body: some View {
        Section("mobile.computer_git.new_branch") {
            if let reason { Text(reason) }
            ComputerGitBranchField(title: "mobile.computer_git.new_branch", name: $git.newBranch)
            Button("mobile.computer_git.action.make_branch") { git.askToMakeBranch() }
                .disabled(!git.canMakeBranch)
        }
    }
}

/// A field for a branch name. It stays left to right.
private struct ComputerGitBranchField: View {
    let title: LocalizedStringKey
    @Binding var name: String

    var body: some View {
        TextField(title, text: $name)
            .font(.body.monospaced())
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
            .environment(\.layoutDirection, .leftToRight)
    }
}

/// A field with more than one line. It has the direction of the text, and of the app while it is empty.
private struct ComputerGitMessageField: View {
    let title: LocalizedStringKey
    @Binding var text: String

    var body: some View {
        TextField(title, text: $text, axis: .vertical).computerGitDirection(of: text)
    }
}
#endif
