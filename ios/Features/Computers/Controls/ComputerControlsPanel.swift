#if canImport(SwiftUI)
    import SwiftUI

    /// The controls panel of a computer chat: model, effort, fast answers, permission mode and plan mode.
    struct ComputerControlsPanel: View {
        @Bindable var controls: ComputerControls

        var body: some View {
            List {
                ComputerControlsProblemRow(problem: controls.problem) { controls.closeProblem() }
                if let block = controls.block, controls.state != nil || controls.isOld {
                    VStack(alignment: .leading) {
                        Text(LocalizedStringKey(block.textKey))
                        Button("mobile.computer_controls.try_again") { Task { await controls.load() } }
                            .buttonStyle(.borderless)
                            .frame(minHeight: 44)
                    }
                }
                if let state = controls.state {
                    Group {
                        modelSection(state)
                        modeSection(state)
                        if controls.model?.hasPlanMode == true || state.settings.isPlanning {
                            Section {
                                toggle("mobile.computer_controls.plan_mode", isOn: state.settings.isPlanning) {
                                    .planMode($0)
                                }
                            } footer: {
                                Text("mobile.computer_controls.plan_mode.effect")
                            }
                        }
                    }
                    .disabled(controls.isWorking || controls.block != nil)
                } else if !controls.isOld {
                    ProgressView().frame(maxWidth: .infinity)
                }
            }
            .navigationTitle("mobile.computer_controls.title")
            .task { await controls.load() }
            .refreshable { await controls.load() }
            .alert(
                "mobile.computer_controls.wider.title", isPresented: asksForMode, presenting: controls.question
            ) { question in
                Button("mobile.computer_controls.wider.confirm") { Task { await controls.confirmQuestion(question) } }
                Button("mobile.computer_controls.cancel", role: .cancel) { controls.cancelQuestion() }
            } message: { question in
                Text(LocalizedStringKey(question.to.controlsEffectKey))
            }
        }

        private var asksForMode: Binding<Bool> {
            Binding(get: { controls.question != nil }, set: { if !$0 { controls.cancelQuestion() } })
        }

        private func modelSection(_ state: ComputerControlsState) -> some View {
            Section {
                Picker(
                    "mobile.computer_controls.model", selection: choice(state.settings.model) { $0.map { .model($0) } }
                ) {
                    if controls.model == nil {
                        Text("mobile.computer_controls.model.none").tag(state.settings.model)
                    }
                    ForEach(state.models) { model in
                        Text(verbatim: ComputerText.name(model.name)).tag(Optional(model.id))
                    }
                }
                if let efforts = controls.model?.efforts, !efforts.isEmpty {
                    Picker("mobile.computer_controls.effort", selection: choice(state.settings.effort) { .effort($0) })
                    {
                        Text("mobile.computer_controls.effort.default").tag(String?.none)
                        ForEach(efforts, id: \.self) { level in effortText(level).tag(Optional(level)) }
                    }
                }
                if controls.model?.hasFastAnswers == true || state.settings.isFast {
                    toggle("mobile.computer_controls.fast", isOn: state.settings.isFast) { .fastAnswers($0) }
                }
            } footer: {
                Text("mobile.computer_controls.next_turn")
            }
        }

        private func modeSection(_ state: ComputerControlsState) -> some View {
            Section {
                ForEach(controls.modes, id: \.self) { mode in
                    Button {
                        Task { await controls.change(.mode(mode)) }
                    } label: {
                        HStack {
                            VStack(alignment: .leading) {
                                Text(LocalizedStringKey(mode.textKey))
                                Text(LocalizedStringKey(mode.controlsEffectKey))
                                    .font(.footnote).foregroundStyle(.secondary)
                                if controls.isAboveLimit(mode) {
                                    Text("mobile.computer_controls.above_limit").font(.footnote)
                                }
                            }
                            Spacer()
                            if state.settings.mode == mode { Image(systemName: "checkmark").accessibilityHidden(true) }
                        }
                    }
                    .disabled(controls.isAboveLimit(mode))
                    .accessibilityAddTraits(state.settings.mode == mode ? .isSelected : [])
                }
            } header: {
                Text("mobile.computer_controls.mode")
            } footer: {
                if let running = state.runningMode, running != state.settings.mode {
                    Text("mobile.computer_controls.running_mode") + Text(verbatim: " ")
                        + Text(LocalizedStringKey(running.textKey))
                }
            }
        }

        /// Shows the value of the computer until the computer takes the new one.
        private func choice(
            _ value: String?, _ change: @escaping (String?) -> ComputerControlChange?
        ) -> Binding<String?> {
            Binding(
                get: { value },
                set: { new in
                    if let change = change(new) { Task { await controls.change(change) } }
                })
        }

        private func toggle(
            _ title: LocalizedStringKey, isOn: Bool, _ change: @escaping (Bool) -> ComputerControlChange
        ) -> some View {
            Toggle(title, isOn: Binding(get: { isOn }, set: { new in Task { await controls.change(change(new)) } }))
        }

        private func effortText(_ level: String) -> Text {
            ComputerControlEffort.textKey(level).map { Text(LocalizedStringKey($0)) }
                ?? Text(verbatim: ComputerText.name(level))
        }
    }

    struct ComputerControlsProblemRow: View {
        let problem: ComputerControlsProblem?
        let close: () -> Void

        var body: some View {
            if let problem {
                HStack {
                    Text(LocalizedStringKey(problem.textKey)).foregroundStyle(.red)
                    Spacer()
                    Button("mobile.computer_controls.close", action: close)
                        .buttonStyle(.borderless)
                        .frame(minWidth: 44, minHeight: 44)
                }
            }
        }
    }
#endif
