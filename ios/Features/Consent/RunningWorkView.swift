#if canImport(UIKit)
import SkynetUI
import SwiftUI

/// Says what still runs after the person took the consent back, and offers to stop it.
struct RunningWorkView: View {
    let model: RunningWorkModel
    let openChat: () -> Void
    /// The work that the confirmation names. A later list must not change what the person agrees to.
    @State private var asked: RunningWork?

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            SkynetBanner(Localized.text("mobile.consent.taken_back"))
            if let work = model.work {
                if work.isEmpty {
                    SkynetText(Localized.text("mobile.consent.nothing_runs"), color: ColorTokens.text2)
                } else {
                    SkynetText(Localized.text("mobile.consent.still_runs", Self.text(work)))
                    if model.isIncomplete { StepFailure(textKey: "mobile.consent.stop_incomplete") }
                    if !work.stoppable.isEmpty {
                        SkynetButton(Localized.text("mobile.consent.stop"), kind: .destructive) {
                            asked = work.stoppable
                        }
                        .accessibilityIdentifier("stop-running-work")
                    }
                    if work.stoppable != work {
                        SkynetText(Localized.text("mobile.consent.stop_in_chat"), color: ColorTokens.text2)
                        SkynetButton(Localized.text("mobile.consent.open_chat"), kind: .secondary, action: openChat)
                    }
                }
            } else if model.failure == nil {
                WorkingIndicator().frame(maxWidth: .infinity)
            }
            if let failure = model.failure {
                StepFailure(textKey: failure.textKey)
                SkynetButton(Localized.text("mobile.common.retry"), kind: .secondary) { Task { await model.load() } }
            }
        }
        .task { await model.load() }
        .alert(
            Localized.text("mobile.consent.stop_question"),
            isPresented: Binding(get: { asked != nil }, set: { if !$0 { asked = nil } }),
            presenting: asked
        ) { work in
            Button(Localized.text("mobile.consent.stop"), role: .destructive) { Task { await model.stop(work) } }
            Button(Localized.text("mobile.common.cancel"), role: .cancel) {}
        } message: { work in
            Text(verbatim: Localized.text("mobile.consent.stop_message", Self.text(work)))
        }
    }

    /// For example "2 runs and 1 chat".
    private static func text(_ work: RunningWork) -> String {
        var parts: [String] = []
        if !work.runs.isEmpty { parts.append(Localized.text("mobile.consent.run_count", work.runs.count)) }
        if !work.turns.isEmpty { parts.append(Localized.text("mobile.consent.chat_count", work.turns.count)) }
        return AIConsentProviders.text(parts, locale: Localized.locale)
    }
}
#endif
