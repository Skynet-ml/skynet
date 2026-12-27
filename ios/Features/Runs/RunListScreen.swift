import PhosphorSwift
import SkynetCore
import SkynetUI
import SwiftUI

/// The person's runs. It needs a navigation stack around it, for its title and search field.
struct RunListScreen: View {
    let store: RunListStore
    let balance: BalanceModel
    let onOpen: (RunSummary) -> Void

    // `nil` shows the runs in each state.
    private static let filters: [RunStatus?] = [nil] + RunStatus.known.map { Optional($0) }

    private var state: RunListModel.State { store.state }
    private var model: RunListModel { store.model }

    var body: some View {
        List {
            // The row settings must go to each row, so a `Group` is right here.
            Group {
                // An empty view still takes the height of a row.
                if balance.state == .empty {
                    EmptyBalanceBanner(balance: balance)
                        .padding(.horizontal, SpacingTokens.lg)
                        .padding(.bottom, SpacingTokens.sm)
                }
                if state.staleTextKey != nil || state.notice != nil {
                    RunMessages(
                        staleTextKey: state.staleTextKey,
                        notice: state.notice,
                        onRetry: { Task { await model.refresh() } },
                        onCloseNotice: { model.dismissNotice() }
                    )
                    .padding(.horizontal, SpacingTokens.lg)
                }
                RunChoiceBar(
                    label: Localized.text("mobile.runs.filter.label"),
                    values: Self.filters,
                    selection: state.filter,
                    title: { Localized.text($0?.textKey ?? "mobile.runs.filter.all") },
                    onSelect: { model.setFilter($0) }
                )
            }
            .listRowInsets(EdgeInsets())
            .listRowSeparator(.hidden)
            .listRowBackground(ColorTokens.background.color)
            content
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(ColorTokens.background.color)
        .navigationTitle(Text(verbatim: Localized.text("mobile.tab.runs")))
        .searchable(
            text: Binding(get: { state.search }, set: { model.setSearch($0) }),
            prompt: Text(verbatim: Localized.text("mobile.runs.search"))
        )
        .refreshable {
            async let balanceLoad: Void = balance.load()
            await model.refresh()
            await balanceLoad
        }
        .runControlDialog(
            state.prompt,
            control: { $0.control },
            onDismiss: { model.dismissPrompt() },
            onConfirm: { prompt in Task { await model.confirm(prompt) } }
        )
        .whileOnScreen(start: { model.start() }, stop: { model.stop() })
        .onNetworkChange { model.networkChanged(isOnline: $0) }
    }

    @ViewBuilder private var content: some View {
        switch state.content {
        case .loading:
            loading
        case .failed(let failure):
            message(
                .warningCircle, title: Localized.text(failure.textKey),
                actionTitle: Localized.text("mobile.common.retry"))
        case .noRuns:
            message(
                .chartLine, title: Localized.text("mobile.runs.empty_title"),
                text: Localized.text("mobile.runs.empty_text"))
        case .noMatch:
            message(
                .magnifyingGlass, title: Localized.text("mobile.runs.no_match.title"),
                text: Localized.text("mobile.runs.no_match.body"),
                // The search did not read all runs.
                actionTitle: state.olderFailed ? Localized.text("mobile.common.retry") : nil
            ) { model.loadMore() }
        case .runs(let sections):
            ForEach(sections) { section in
                Section {
                    ForEach(section.runs) { run in row(run) }
                } header: {
                    SkynetText(
                        Localized.text(section.group.textKey), style: TypeTokens.secondary, color: ColorTokens.text2
                    )
                    .textCase(nil)
                }
            }
            if state.olderFailed {
                SkynetButton(Localized.text("mobile.common.retry"), kind: .plain) { model.loadMore() }
                    .frame(maxWidth: .infinity)
                    .listRowSeparator(.hidden)
                    .listRowBackground(ColorTokens.background.color)
            } else if !state.hasAllRuns {
                // The id changes with each page, so a page that adds no visible row still asks for the next one.
                loading
                    .id(state.loadedCount)
                    .onAppear { model.loadMore(automatic: true) }
            }
        }
    }

    private var loading: some View {
        ProgressView()
            .accessibilityLabel(Localized.text("mobile.common.loading"))
            .frame(maxWidth: .infinity, minHeight: TouchTarget.minimum)
            .listRowSeparator(.hidden)
            .listRowBackground(ColorTokens.background.color)
    }

    private func message(
        _ icon: Ph, title: String, text: String? = nil, actionTitle: String? = nil, action: (() -> Void)? = nil
    ) -> some View {
        SkynetEmptyState(icon: icon, title: title, message: text, actionTitle: actionTitle) {
            if let action { action() } else { Task { await model.refresh() } }
        }
        .listRowSeparator(.hidden)
        .listRowBackground(ColorTokens.background.color)
    }

    private func row(_ run: RunSummary) -> some View {
        let score = run.scores.map { RunScoreText($0, locale: Localized.locale) }
        let status = Localized.text(run.status.textKey)
        let time = run.createdAt?.formatted(
            Date.RelativeFormatStyle(presentation: .named, locale: Localized.locale))
        return SkynetListRow(
            run.name ?? leftToRight(run.id),
            detail: [status, time].compactMap { $0 }.joined(separator: " · "),
            value: score.flatMap { Self.scoreText($0) },
            icon: run.status.icon
        ) { onOpen(run) }
            .accessibilityLabel(
                [run.name ?? run.id, status, score.flatMap { Self.spokenScore($0) }, time].compactMap { $0 }
                    .joined(separator: ", "))
            .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                ForEach(RunControl.inOrder(state.controls(for: run)), id: \.self) { control in
                    // No destructive role: it would take the row away before the person confirms.
                    Button {
                        model.ask(control, for: run)
                    } label: {
                        Text(verbatim: Localized.text(control.titleKey))
                    }
                    .tint((control == .cancel ? ColorTokens.destructive : ColorTokens.statusPaused).color)
                }
            }
            .listRowBackground(ColorTokens.background.color)
            .listRowSeparatorTint(ColorTokens.border.color)
    }

    private static func scoreText(_ score: RunScoreText) -> String? {
        guard let now = score.now ?? score.start else { return nil }
        guard score.now != nil, let change = score.change else { return leftToRight(now) }
        return leftToRight("\(now) (\(change))")
    }

    private static func spokenScore(_ score: RunScoreText) -> String? {
        guard let now = score.now, let start = score.start else { return nil }
        return Localized.text("mobile.runs.row.score", now, start)
    }
}
