#if canImport(SwiftUI)
    import SkynetCore
    import SwiftUI

    /// "Allow for this session" on an approval card. The approval card of the chat shows it.
    struct ComputerSessionAllowButton: View {
        let allowance: ComputerSessionAllowance
        let request: ComputerChatApproval

        var body: some View {
            if allowance.sending == request {
                ProgressView().accessibilityLabel(Text("mobile.computer_controls.session.sending"))
            } else if allowance.isOffered(request) {
                Button("mobile.computer_controls.session.allow") { allowance.ask(request) }
                    .frame(minHeight: 44)
            }
        }
    }

    extension View {
        /// Shows the second tap. Put it on the chat one time, because a card can go away during the question.
        func computerSessionAllowance(_ allowance: ComputerSessionAllowance) -> some View {
            sheet(item: Binding(get: { allowance.asked }, set: { if $0 == nil { allowance.cancel() } })) { request in
                NavigationStack {
                    List {
                        Section {
                            Text(LocalizedStringKey(request.reachKey ?? "")).font(.headline)
                            Text(verbatim: request.shownCommand ?? "").font(.body.monospaced())
                                .environment(\.layoutDirection, .leftToRight)
                        } footer: {
                            Text("mobile.computer_controls.session.end")
                        }
                    }
                    .navigationTitle("mobile.computer_controls.session.allow")
                    .navigationBarTitleDisplayMode(.inline)
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) {
                            Button("mobile.computer_controls.cancel") { allowance.cancel() }
                        }
                        ToolbarItem(placement: .confirmationAction) {
                            Button("mobile.computer_controls.session.confirm") {
                                Task { await allowance.confirm(request) }
                            }
                        }
                    }
                }
                .presentationDetents([.medium, .large])
            }
        }
    }

    /// Says why "Allow for this session" did not work, also when the card is gone.
    struct ComputerSessionFailureRow: View {
        let allowance: ComputerSessionAllowance

        var body: some View {
            if let failure = allowance.failure {
                VStack(alignment: .leading) {
                    Text(verbatim: failure.request.shownCommand ?? "").font(.footnote.monospaced()).lineLimit(2)
                    ComputerControlsProblemRow(problem: failure.problem) { allowance.closeFailure() }
                }
            }
        }
    }
#endif
