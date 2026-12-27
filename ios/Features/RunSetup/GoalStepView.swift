import SkynetCore
import SkynetUI
import SwiftUI

/// Step 3 before the chat exists: what must get better, and how to measure it.
struct GoalStepView: View {
    let state: RunSetupFlow.State
    let flow: RunSetupFlow
    // The fields own their text, so that the cursor never waits for the model.
    @State private var goal = ""
    @State private var measure = ""

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.lg) {
            if let problem = state.chatProblem {
                SkynetBanner(Localized.setup(problem.text), kind: .error)
            }
            SetupSection(title: Localized.setup("goal.improve")) {
                SetupField(label: Localized.setup("goal.improve"), text: $goal, isSentence: true)
            }
            SetupSection(title: Localized.setup("goal.measure")) {
                SetupField(label: Localized.setup("goal.measure"), text: $measure, isSentence: true)
            }
            if state.isStartingChat {
                SetupLoading()
            } else {
                SkynetButton(Localized.setup("continue")) { Task { await flow.sendGoal() } }
                    .disabled(!state.canSendGoal)
            }
        }
        .disabled(state.isStartingChat)
        .onAppear {
            goal = state.goal
            measure = state.measure
        }
        .onChange(of: goal) { save() }
        .onChange(of: measure) { save() }
    }

    private func save() {
        flow.setGoal(goal, measure: measure)
    }
}
