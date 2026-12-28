import SkynetUI
import SwiftUI

extension View {
    /// Shows the sentence over this view when `model` asks for it. Set it one time, on the shell.
    func pushPrompt(_ model: PushPromptModel) -> some View {
        skynetSheet(
            Localized.text("mobile.push.title"),
            isPresented: Binding(
                get: { model.isShown },
                set: { isShown in if !isShown { Task { await model.closed() } } }
            )
        ) {
            SkynetText(Localized.text("mobile.push.explain"))
            SkynetButton(Localized.text("mobile.push.continue")) { Task { await model.answer(accepted: true) } }
            SkynetButton(Localized.text("mobile.push.not_now"), kind: .secondary) {
                Task { await model.answer(accepted: false) }
            }
        }
    }
}
