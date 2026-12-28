import SkynetCore
import SkynetUI
import SwiftUI
import UIKit

/// The notification part of the Account tab. It does not scroll by itself.
struct PushSettingsView: View {
    let model: PushSettingsModel
    /// False when another part of the screen failed for the same reason and has the button for both.
    let hasOwnRetry: Bool
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.md) {
            SkynetText(Localized.text("mobile.push.title"), style: TypeTokens.heading)
                .accessibilityAddTraits(.isHeader)
            if model.isAvailable { permission }
            events
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task { await model.load() }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { Task { await model.readPermission() } }
        }
    }

    @ViewBuilder private var permission: some View {
        switch model.permission {
        case .openSettings:
            SkynetBanner(
                Localized.text("mobile.push.off"),
                actionTitle: Localized.text("mobile.push.open_settings"),
                action: openSettings
            )
        case .canTurnOn:
            SkynetBanner(
                Localized.text("mobile.push.off"),
                actionTitle: Localized.text("mobile.push.turn_on"),
                action: { Task { await model.turnOn() } }
            )
        case .on, nil:
            EmptyView()
        }
    }

    @ViewBuilder private var events: some View {
        switch model.status {
        case .loading:
            ProgressView()
                .frame(minHeight: TouchTarget.minimum)
                .accessibilityLabel(Text(verbatim: Localized.text("mobile.common.loading")))
        case .failed where !hasOwnRetry:
            SkynetBanner(Localized.text("mobile.push.load_error"), kind: .error)
        case .failed:
            SkynetBanner(
                Localized.text("mobile.push.load_error"),
                kind: .error,
                actionTitle: Localized.text("mobile.common.retry"),
                action: { Task { await model.retry() } }
            )
        case .ready where !model.isAvailable:
            SkynetText(
                Localized.text("mobile.push.unavailable"), style: TypeTokens.secondary, color: ColorTokens.text2)
        case .ready:
            SkynetText(Localized.text("mobile.push.events"), style: TypeTokens.secondary, color: ColorTokens.text2)
            if model.saveFailed {
                SkynetBanner(
                    Localized.text("mobile.push.save_error"),
                    kind: .error,
                    onClose: { model.closeSaveError() }
                )
            }
            ForEach(model.rows, id: \.eventType) { row in
                Toggle(isOn: isOn(row)) { SkynetText(Localized.text(row.labelKey)) }
                    .tint(ColorTokens.primaryFill.color)
                    .frame(minHeight: TouchTarget.minimum)
            }
        }
    }

    private func isOn(_ row: PushPreferences.Row) -> Binding<Bool> {
        Binding(get: { row.isOn }, set: { isOn in Task { await model.set(row, isOn: isOn) } })
    }

    private func openSettings() {
        if let url = URL(string: UIApplication.openNotificationSettingsURLString) { openURL(url) }
    }
}
