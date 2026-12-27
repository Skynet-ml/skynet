import SkynetCore
import SkynetUI
import SwiftUI

/// Step 2: the repository and its branch.
struct RepositoryStepView: View {
    let state: RepositoryPickerModel.State
    let model: RepositoryPickerModel
    let onContinue: () -> Void
    @State private var showsAll = false
    // The field owns its text, so that the cursor never waits for the model.
    @State private var search = ""
    @State private var branchSearch = ""

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.lg) {
            if let repository = state.repository, !showsAll {
                SkynetListRow(
                    leftToRight(repository.fullName), detail: privacy(of: repository), icon: .gitBranch
                ) { showsAll = true }
                branches(of: repository)
            } else {
                repositories
            }
        }
        // Also after a return from the sign-in, because the list can be from before it.
        .task { await model.load() }
        .onChange(of: search) { _, text in Task { await model.setSearch(text) } }
        .onChange(of: branchSearch) { _, text in model.setBranchSearch(text) }
        .onAppear {
            search = state.search
            branchSearch = state.branchSearch
        }
    }

    @ViewBuilder private var repositories: some View {
        SetupField(label: Localized.setup("repository.search"), text: $search)
        if let problem = state.problem {
            problemBanner(problem) { await model.load() }
        }
        if state.isLoading { SetupLoading() }
        LazyVStack(alignment: .leading, spacing: 0) {
            ForEach(state.repositories) { repository in
                SetupChoice(
                    title: leftToRight(repository.fullName), detail: privacy(of: repository),
                    isChosen: repository.id == state.repository?.id
                ) {
                    showsAll = false
                    branchSearch = ""
                    Task { await model.choose(repository) }
                }
            }
        }
        if state.hasMoreRepositories {
            SkynetButton(Localized.setup("show_more"), kind: .plain) { model.showMoreRepositories() }
        }
        if state.repositories.isEmpty, !state.isLoading, state.problem == nil {
            SkynetText(Localized.setup("repository.none"), color: ColorTokens.text2)
        }
        if state.isCapped {
            SkynetText(Localized.setup("repository.capped"), style: TypeTokens.secondary, color: ColorTokens.text3)
        }
    }

    @ViewBuilder private func branches(of repository: RunSetupRepository) -> some View {
        if let problem = state.branchProblem {
            problemBanner(problem) { await model.choose(repository) }
        } else if state.isLoadingBranches {
            SetupLoading()
        } else if state.isRepositoryEmpty {
            SkynetBanner(Localized.setup("repository.empty"), kind: .warning)
        } else {
            SetupSection(title: Localized.setup("branch.title")) {
                SetupField(label: Localized.setup("branch.search"), text: $branchSearch)
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(state.branches, id: \.self) { branch in
                        SetupChoice(title: leftToRight(branch), isChosen: branch == state.branch) {
                            model.chooseBranch(branch)
                        }
                    }
                }
                if let typed = state.typedBranch {
                    SetupChoice(
                        title: Localized.setup("branch.typed", leftToRight(typed)),
                        isChosen: typed == state.branch
                    ) { model.chooseBranch(typed) }
                } else if state.branches.isEmpty {
                    SkynetText(Localized.setup("branch.none"), color: ColorTokens.text2)
                }
                if state.hasMoreBranches {
                    SkynetButton(Localized.setup("show_more"), kind: .plain) { model.showMoreBranches() }
                }
            }
            SkynetButton(Localized.setup("continue"), action: onContinue)
                .accessibilityIdentifier("setup-continue")
                .disabled(state.pick == nil)
        }
    }

    private func privacy(of repository: RunSetupRepository) -> String? {
        repository.isPrivate == true ? Localized.setup("repository.private") : nil
    }

    private func problemBanner(_ problem: RunSetupProblem, retry: @escaping () async -> Void) -> some View {
        SkynetBanner(
            Localized.setup(problem.text), kind: .error, actionTitle: Localized.text("mobile.common.retry")
        ) { Task { await retry() } }
    }
}
