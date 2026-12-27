import Accessibility
import SkynetCore
import SkynetUI
import SwiftUI

/// The run setup, from the connection to the started run.
///
/// `chat` shows the chat of the goal step, in its own scroll view.
struct RunSetupView<Chat: View>: View {
    @State private var model: RunSetupScreenModel
    private let onClose: () -> Void
    private let onOpenRun: (String) -> Void
    private let chat: (String) -> Chat
    @Environment(\.scenePhase) private var scenePhase

    /// - Parameters:
    ///   - onOpenRun: Opens the run with this id. The setup is done then.
    ///   - chat: The chat with this id.
    init(
        model: RunSetupScreenModel, onClose: @escaping () -> Void, onOpenRun: @escaping (String) -> Void,
        @ViewBuilder chat: @escaping (String) -> Chat
    ) {
        _model = State(initialValue: model)
        self.onClose = onClose
        self.onOpenRun = onOpenRun
        self.chat = chat
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            if model.state.step == .goal, let id = model.state.conversationID {
                chat(id).frame(maxWidth: .infinity, maxHeight: .infinity)
                SkynetButton(Localized.setup("review.title")) { model.flow.openReview() }
                    .padding(SpacingTokens.lg)
            } else {
                ScrollView {
                    step
                        .padding(SpacingTokens.lg)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                // Each step starts at its top.
                .id(model.state.step)
                .scrollDismissesKeyboard(.interactively)
            }
        }
        .background(ColorTokens.background.color)
        .task { await model.flow.enterForeground() }
        .onDisappear { model.flow.enterBackground() }
        .onChange(of: scenePhase) { _, phase in
            switch phase {
            case .active: Task { await model.flow.enterForeground() }
            case .background: model.flow.enterBackground()
            default: break
            }
        }
        .onChange(of: model.review?.notice) { _, notice in
            guard let notice else { return }
            AccessibilityNotification.Announcement(Localized.setup(notice.text)).post()
        }
    }

    private var header: some View {
        HStack(spacing: SpacingTokens.sm) {
            if canGoBack {
                SkynetButton(icon: .caretLeft, label: Localized.setup("back")) { model.flow.back() }
            }
            SkynetText(Localized.setup(model.state.step.title), style: TypeTokens.title)
                .accessibilityAddTraits(.isHeader)
                .frame(maxWidth: .infinity, alignment: .leading)
            SkynetButton(icon: .x, label: Localized.text("mobile.common.close"), action: onClose)
        }
        .padding(.horizontal, SpacingTokens.lg)
        .padding(.vertical, SpacingTokens.sm)
    }

    private var canGoBack: Bool {
        // SwiftUI follows only the copied states, so it must read one that changes with the answer.
        _ = model.review
        return model.flow.canGoBack
    }

    @ViewBuilder private var step: some View {
        let flow = model.flow
        switch model.state.step {
        case .connect:
            ConnectStepView(state: model.gitHub, model: flow.gitHub)
        case .repository:
            RepositoryStepView(state: model.picker, model: flow.picker) { flow.confirmRepository() }
        case .goal:
            GoalStepView(state: model.state, flow: flow)
        case .review:
            if let state = model.review, let review = flow.review {
                ReviewStepView(
                    state: state, model: review, onAskForChange: { flow.askForChange() },
                    onContinue: { flow.goToStart() })
            }
        case .start:
            if let state = model.review, let review = flow.review {
                StartStepView(state: state, model: review, onOpenRun: onOpenRun)
            }
        }
    }
}
