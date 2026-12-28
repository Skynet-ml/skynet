import PhosphorSwift
import SkynetCore
import SkynetUI
import SwiftUI

/// One run. It needs a navigation stack around it, for its title and back button.
struct RunDetailScreen: View {
    enum Part: String, CaseIterable {
        case overview, best, files, log, usage
    }

    let store: RunDetailStore
    let repeatStore: RunRepeatStore
    /// The copy is in the chat with this id.
    let onCopied: (String) -> Void
    @State private var part = Part.overview

    private var state: RunDetailModel.State { store.state }
    private var model: RunDetailModel { store.model }

    var body: some View {
        // Not a `Group`: it would give the modifiers to each branch, and a change between them would stop
        // and start the model.
        ZStack {
            if let run = state.run {
                page(run)
            } else {
                noRun
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(ColorTokens.background.color)
        .navigationTitle(Text(verbatim: state.run?.name ?? leftToRight(model.runID)))
        .navigationBarTitleDisplayMode(.inline)
        .runControlDialog(
            state.prompt,
            control: { $0 },
            onDismiss: { model.dismissPrompt() },
            onConfirm: { control in Task { await model.confirm(control) } }
        )
        .whileOnScreen(start: { model.start() }, stop: { model.stop() })
        .onNetworkChange { model.networkChanged(isOnline: $0) }
    }

    private func page(_ run: RunDetail) -> some View {
        VStack(spacing: 0) {
            RunMessages(
                staleTextKey: state.staleTextKey,
                notice: state.notice,
                onRetry: { refresh() },
                onCloseNotice: { model.dismissNotice() }
            )
            .padding(.horizontal, SpacingTokens.lg)
            RunChoiceBar(
                label: Localized.text("mobile.tab.runs"),
                values: Part.allCases,
                selection: part,
                title: { Localized.text("mobile.runs.part.\($0.rawValue)") },
                onSelect: { part = $0 }
            )
            switch part {
            case .overview:
                RunOverviewPart(run: run, state: state, onControl: { model.ask($0) }) {
                    RunRepeatPart(
                        store: repeatStore, status: run.status,
                        isEnabled: !state.isOffline && !state.isStale && state.busy == nil,
                        onRunChanged: { refresh() }, onCopied: onCopied)
                }
                .refreshable { await model.refresh() }
            case .best:
                RunBestPart(run: run)
                    .refreshable { await model.refresh() }
            case .files: RunFilesPart(run: run, files: state.files, opened: state.opened, model: model)
            case .log: RunLogPart(state: state, onVisible: { model.setLogVisible($0) })
            case .usage: RunUsagePart(run: run, usage: state.usage, model: model)
            }
        }
    }

    @ViewBuilder private var noRun: some View {
        switch state.phase {
        case .notFound:
            SkynetEmptyState(icon: .magnifyingGlass, title: Localized.text("errors.not_found"))
        case .failed(let failure):
            SkynetEmptyState(
                icon: .warningCircle, title: Localized.text(failure.textKey),
                actionTitle: Localized.text("mobile.common.retry"), action: { refresh() })
        case .loading, .ready:
            ProgressView().accessibilityLabel(Localized.text("mobile.common.loading"))
        }
    }

    private func refresh() { Task { await model.refresh() } }
}

/// State, score, budget and the controls.
private struct RunOverviewPart<Repeat: View>: View {
    let run: RunDetail
    let state: RunDetailModel.State
    let onControl: (RunControl) -> Void
    @ViewBuilder let repeatPart: Repeat

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                if let reason = run.reason {
                    SkynetBanner(Localized.text(reason.textKey), kind: reason.bannerKind)
                }
                VStack(spacing: 0) {
                    SkynetListRow(
                        Localized.text("mobile.runs.status.title"), value: Localized.text(run.status.textKey),
                        icon: run.status.icon)
                    if let startedAt = run.startedAt {
                        SkynetListRow(
                            Localized.text("mobile.runs.started"),
                            value: startedAt.formatted(
                                Date.FormatStyle(date: .abbreviated, time: .shortened, locale: Localized.locale)))
                    }
                    workTime
                }
                score
                if let scores = run.scores, !run.points.isEmpty {
                    ScoreChartView(ScoreSeries(
                        // The chart counts its versions from 0 and shows them from 1.
                        candidates: run.points.map { .init(id: $0.number - 1, score: $0.score) },
                        baseline: scores.start, isLowerBetter: scores.lowerIsBetter))
                }
                if let budget = run.budget { self.budget(budget) }
                controls
                repeatPart
            }
            .padding(SpacingTokens.lg)
        }
    }

    private var workTime: some View {
        TimelineView(.periodic(from: .now, by: 15)) { context in
            if let seconds = run.workSeconds(loadedAt: state.loadedAt, now: context.date) {
                SkynetListRow(
                    Localized.text("mobile.runs.time"), value: RunNumbers.time(seconds, locale: Localized.locale))
            }
        }
    }

    @ViewBuilder private var score: some View {
        if let scores = run.scores {
            let text = RunScoreText(scores, locale: Localized.locale)
            VStack(alignment: .leading, spacing: 0) {
                if let now = text.now {
                    SkynetListRow(Localized.text("mobile.runs.score.now"), value: leftToRight(now))
                }
                if let start = text.start {
                    SkynetListRow(Localized.text("mobile.runs.score.start"), value: leftToRight(start))
                }
                if let change = text.change {
                    SkynetListRow(Localized.text("mobile.runs.score.change"), value: leftToRight(change))
                }
                if scores.lowerIsBetter {
                    SkynetText(
                        Localized.text("mobile.runs.score.lower_is_better"), style: TypeTokens.caption,
                        color: ColorTokens.text3)
                }
            }
        } else {
            SkynetText(
                Localized.text("mobile.runs.score.none"), style: TypeTokens.secondary, color: ColorTokens.text2)
        }
    }

    private func budget(_ budget: RunBudget) -> some View {
        let used = RunNumbers.money(budget.usedCents, locale: Localized.locale)
        let limit = RunNumbers.money(budget.limitCents, locale: Localized.locale)
        return VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            SkynetListRow(
                Localized.text("mobile.runs.budget.title"),
                detail: budget.isUncapped
                    ? Localized.text("mobile.runs.budget.open", used)
                    : Localized.text("mobile.runs.budget.used", used, limit))
            if let share = budget.usedShare {
                ProgressView(value: share)
                    .tint(ColorTokens.inkFill.color)
                    // The row above says the same in words.
                    .accessibilityHidden(true)
            }
        }
    }

    @ViewBuilder private var controls: some View {
        let allowed = RunControl.inOrder(state.controls)
        if state.busy != nil {
            ProgressView()
                .accessibilityLabel(Localized.text("mobile.common.loading"))
                .frame(maxWidth: .infinity, minHeight: TouchTarget.minimum)
        } else if !allowed.isEmpty {
            VStack(alignment: .leading, spacing: SpacingTokens.sm) {
                ForEach(allowed, id: \.self) { control in
                    SkynetButton(
                        Localized.text(control.titleKey), kind: control == .cancel ? .destructive : .secondary
                    ) { onControl(control) }
                }
            }
        }
    }
}

/// The best version: which files it changes, and its pull request.
private struct RunBestPart: View {
    let run: RunDetail
    // It stays after the sheet closes, so that the sheet is not empty while it goes away.
    @State private var opened: RunFileChange?
    @State private var isDiffShown = false
    @Environment(\.openURL) private var openURL

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: SpacingTokens.lg) {
                pullRequest
                if let key = run.bestTextKey {
                    SkynetText(Localized.text(key), color: ColorTokens.text2)
                }
                switch run.best {
                case .changes(let changes):
                    SkynetText(Localized.text("mobile.runs.best.files"), style: TypeTokens.heading)
                        .accessibilityAddTraits(.isHeader)
                    ForEach(changes) { change in row(change) }
                case .text(let text):
                    SkynetText(text)
                case .none, .startingPoint:
                    EmptyView()
                }
            }
            .padding(SpacingTokens.lg)
        }
        .skynetSheet(opened.map { runFileName($0.path) } ?? "", isPresented: $isDiffShown) {
            if let opened { RunDiffView(change: opened).id(opened.path) }
        }
    }

    private func row(_ change: RunFileChange) -> some View {
        let old = change.kind == .renamed ? change.oldPath.map(leftToRight) : nil
        return SkynetListRow(
            leftToRight(change.path),
            detail: [Localized.text(change.kind.textKey), old].compactMap { $0 }.joined(separator: " · "),
            value: change.isBinary ? nil : leftToRight("+\(change.addedCount) −\(change.removedCount)"),
            action: {
                opened = change
                isDiffShown = true
            })
    }

    @ViewBuilder private var pullRequest: some View {
        switch run.pullRequest {
        case .open(let url, _):
            SkynetButton(Localized.text("mobile.runs.best.pull_request"), icon: .gitPullRequest) { openURL(url) }
        case .branch(let url, _):
            SkynetButton(Localized.text("mobile.runs.best.branch"), icon: .gitBranch) { openURL(url) }
        case .failed:
            SkynetBanner(Localized.text("mobile.runs.best.pr_failed"), kind: .warning)
        case nil:
            EmptyView()
        }
    }
}

/// The log. It stays at its end while new lines arrive, until the person scrolls up.
private struct RunLogPart: View {
    let state: RunDetailModel.State
    let onVisible: (Bool) -> Void

    var body: some View {
        VStack(spacing: 0) {
            if let key = state.logPhase.textKey {
                SkynetText(Localized.text(key), style: TypeTokens.caption, color: ColorTokens.text2)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, SpacingTokens.lg)
                    .padding(.bottom, SpacingTokens.sm)
            }
            if state.logLines.isEmpty {
                SkynetEmptyState(icon: .fileText, title: Localized.text("mobile.runs.log.empty"))
                    .frame(maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: SpacingTokens.md) {
                        ForEach(state.logLines) { line in RunLogRow(line: line) }
                    }
                    .padding(SpacingTokens.lg)
                }
                .defaultScrollAnchor(.bottom)
                // The log is English.
                .environment(\.layoutDirection, .leftToRight)
            }
        }
        .onAppear { onVisible(true) }
        .onDisappear { onVisible(false) }
    }
}

private struct RunLogRow: View {
    let line: RunLogLine

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.xs) {
            SkynetText(
                [time, line.level, line.source].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · "),
                style: TypeTokens.caption, color: color)
            SkynetText(line.message, style: TypeTokens.code)
                .textSelection(.enabled)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }

    private var time: String? {
        line.time?.formatted(Date.FormatStyle(date: .omitted, time: .standard, locale: Localized.locale))
    }

    private var color: ColorToken {
        line.isError ? ColorTokens.danger : line.isWarning ? ColorTokens.warning : ColorTokens.text3
    }
}

/// Tokens and cost, as facts.
private struct RunUsagePart: View {
    let run: RunDetail
    let usage: RunPart<RunUsage>
    let model: RunDetailModel

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                if let failure = usage.failure {
                    SkynetBanner(
                        Localized.text(failure.textKey), kind: .warning,
                        actionTitle: Localized.text("mobile.common.retry"),
                        action: { Task { await model.loadUsage() } })
                }
                if let value = usage.value {
                    facts(value)
                } else if usage.failure == nil {
                    ProgressView()
                        .accessibilityLabel(Localized.text("mobile.common.loading"))
                        .frame(maxWidth: .infinity, minHeight: TouchTarget.minimum)
                }
            }
            .padding(SpacingTokens.lg)
        }
        .refreshable { await model.loadUsage() }
        // Costs change when the state does. While the run works, pull to refresh.
        .task(id: run.status) { await model.loadUsage() }
    }

    @ViewBuilder private func facts(_ usage: RunUsage) -> some View {
        let total = usage.total
        let groups = usage.groups(by: .model)
        if groups.isEmpty {
            SkynetEmptyState(icon: .coins, title: Localized.text("mobile.runs.usage.empty"))
        } else {
            if usage.isSettling { SkynetBanner(Localized.text("mobile.runs.usage.settling")) }
            VStack(spacing: 0) {
                SkynetListRow(Localized.text("mobile.runs.usage.total"), value: money(total.chargedCents))
                if total.ownKeyCalls > 0 {
                    SkynetListRow(
                        Localized.text("mobile.runs.usage.own_key"),
                        value: total.ownKeyCents.map { money($0) } ?? Localized.text("mobile.runs.usage.unknown"))
                }
                SkynetListRow(Localized.text("mobile.runs.usage.input"), value: count(total.inputTokens))
                SkynetListRow(Localized.text("mobile.runs.usage.output"), value: count(total.outputTokens))
                if total.cachedInputTokens > 0 {
                    SkynetListRow(Localized.text("mobile.runs.usage.cached"), value: count(total.cachedInputTokens))
                }
                SkynetListRow(Localized.text("mobile.runs.usage.calls"), value: count(total.calls))
            }
            if total.callsWithoutTokens > 0 {
                SkynetText(
                    Localized.text("mobile.runs.usage.partial"), style: TypeTokens.caption, color: ColorTokens.text3)
            }
            SkynetText(Localized.text("mobile.runs.usage.by_model"), style: TypeTokens.heading)
                .accessibilityAddTraits(.isHeader)
            VStack(spacing: 0) {
                ForEach(groups) { group in
                    SkynetListRow(
                        group.textKey.map { Localized.text($0) } ?? leftToRight(group.key ?? ""),
                        detail: group.isModelWork
                            ? Localized.text(
                                "mobile.runs.usage.tokens", count(group.total.inputTokens),
                                count(group.total.outputTokens)) : nil,
                        value: money(group.total.chargedCents))
                }
            }
        }
    }

    private func money(_ cents: Decimal) -> String { RunNumbers.money(cents, locale: Localized.locale) }
    private func count(_ value: Int) -> String { RunNumbers.count(value, locale: Localized.locale) }
}
