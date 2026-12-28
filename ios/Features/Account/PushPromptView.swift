import SkynetUI
import SwiftUI

extension View {
    /// Shows the sentence over this view when `model` asks for it. Set it one time, on the shell.
    ///
    /// - Parameter isHeld: Another cover is open. iOS shows no sheet below it, so the sentence waits.
    func pushPrompt(_ model: PushPromptModel, isHeld: Bool) -> some View {
        skynetSheet(
            Localized.text("mobile.push.title"),
            isPresented: Binding(
                get: { model.isShown && !isHeld },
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
