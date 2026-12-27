#if canImport(UIKit)
import PhosphorSwift
import SwiftUI

#if DEBUG
/// Shows every base part, to check languages, dark mode, large text and VoiceOver on an iPhone.
public struct BasePartsView: View {
    @State private var showsSheet = false

    public init() {}

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                SkynetText(Localized.text("mobile.nav.home"), style: TypeTokens.display)
                SkynetText(Localized.text("errors.network"))
                SkynetCode("let main = \"main.py\"")
                SkynetButton(Localized.text("mobile.licenses.title")) { showsSheet = true }
                SkynetButton(Localized.text("mobile.common.retry"), icon: .arrowClockwise, kind: .secondary) {}
                SkynetButton(Localized.text("mobile.common.cancel"), kind: .destructive) {}
                SkynetListRow(
                    Localized.text("mobile.nav.account"),
                    detail: Localized.text("mobile.common.loading"),
                    value: Localized.text("mobile.common.items", 3),
                    icon: .user
                ) {}
                ForEach(BannerKind.allCases, id: \.self) { kind in
                    SkynetBanner(
                        Localized.text("errors.generic"),
                        kind: kind,
                        actionTitle: Localized.text("mobile.common.retry"),
                        onClose: {},
                        action: {}
                    )
                }
                SkynetEmptyState(
                    icon: .folderOpen,
                    title: Localized.text("mobile.common.items", 0),
                    message: Localized.text("errors.not_found"),
                    actionTitle: Localized.text("mobile.common.retry")
                )
            }
            .padding(SpacingTokens.lg)
        }
        .background(ColorTokens.background.color)
        .skynetSheet(Localized.text("mobile.licenses.title"), isPresented: $showsSheet) {
            SkynetText(Localized.text("mobile.licenses.intro"))
        }
    }
}

#Preview { BasePartsView() }
#endif
#endif
