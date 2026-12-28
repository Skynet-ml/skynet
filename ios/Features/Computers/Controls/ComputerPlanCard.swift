#if canImport(SwiftUI)
    import SwiftUI

    /// The plan of the agent with its two answers. The app passes the view that shows the Markdown.
    struct ComputerPlanCard<Content: View>: View {
        @Bindable var controls: ComputerControls
        @ViewBuilder let content: (String) -> Content

        var body: some View {
            VStack(alignment: .leading) {
                // The reason stays when the plan is gone.
                ComputerControlsProblemRow(problem: controls.problem) { controls.closeProblem() }
                if let plan = controls.state?.plan {
                    Text("mobile.computer_controls.plan").font(.headline)
                    content(plan.markdown)
                    Picker("mobile.computer_controls.plan.approve_mode", selection: $controls.planMode) {
                        ForEach(controls.modes.filter { !controls.isAboveLimit($0) }, id: \.self) { mode in
                            Text(LocalizedStringKey(mode.textKey)).tag(mode)
                        }
                    }
                    Text(LocalizedStringKey(controls.planMode.controlsEffectKey))
                        .font(.footnote).foregroundStyle(.secondary)
                    Button("mobile.computer_controls.plan.approve") {
                        let mode = controls.planMode
                        Task { await controls.approve(plan, mode: mode) }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(controls.isWorking || controls.approveBlock(plan) != nil)
                    if let block = controls.approveBlock(plan) { Text(LocalizedStringKey(block.textKey)).font(.footnote) }
                    TextField(
                        "mobile.computer_controls.plan.feedback_placeholder", text: $controls.feedback, axis: .vertical)
                    Button("mobile.computer_controls.plan.feedback") { Task { await controls.revise(plan) } }
                        .buttonStyle(.bordered)
                        .disabled(!controls.canRevise)
                    if controls.planBlock == nil, let block = controls.feedbackBlock {
                        Text(LocalizedStringKey(block.textKey)).font(.footnote)
                    }
                }
            }
        }
    }
#endif
