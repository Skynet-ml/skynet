#if canImport(UIKit)
import PhosphorSwift
import SwiftUI

/// Shows every base part, to check languages, dark mode, large text and VoiceOver on an iPhone.
///
/// No build condition here: a package does not see the app's `DEVELOPMENT`. The app opens it only in development.
public struct BasePartsView: View {
    @State private var showsSheet = false
    @State private var showsLicenses = false

    private static let markdown = """
        ## Result of `main.py`

        A **bold** and *italic* text with [a link](https://example.com) and `code()`.

        הטקסט בעברית, עם `main.py` ועם English באמצע.

        - [x] one
        - [ ] שתיים

        | Name | Score | Notes |
        | :--- | ---: | --- |
        | first | 0.5 | A long note that needs more than one line in its cell |

        ```python
        def run(x):  # הערה
            return x + 1
        ```

        $$\\sqrt{x}$$
        """

    private static let diff = """
        --- a/main.py
        +++ b/main.py
        @@ -1,2 +1,2 @@
         def run(x):
        -    return x
        +    return x + 1
        """

    private static let scores = ScoreSeries(
        candidates: [0.5, 0.4, nil, 0.7, 0.65].enumerated().map { .init(id: $0.offset, score: $0.element) }, baseline: 0.45
    )

    public init() {}

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                SkynetText(Localized.text("mobile.nav.home"), style: TypeTokens.display)
                SkynetText(Localized.text("errors.network"))
                SkynetCode("let main = \"main.py\"")
                SkynetButton(Localized.text("mobile.licenses.title")) { showsLicenses = true }
                    .sheet(isPresented: $showsLicenses) { LicensesView() }
                SkynetButton(Localized.text("mobile.common.retry"), icon: .arrowClockwise, kind: .secondary) {}
                SkynetButton(Localized.text("mobile.common.cancel"), kind: .destructive) {}
                SkynetListRow(
                    Localized.text("mobile.nav.account"),
                    detail: Localized.text("mobile.common.loading"),
                    value: Localized.text("mobile.common.items", 3),
                    icon: .user
                ) { showsSheet = true }
                ForEach(BannerKind.allCases, id: \.self) { kind in
                    SkynetBanner(
                        Localized.text("errors.generic"),
                        kind: kind,
                        actionTitle: Localized.text("mobile.common.retry"),
                        onClose: {},
                        action: {}
                    )
                }
                MarkdownView(MarkdownDocument(Self.markdown))
                DiffView(UnifiedDiff(Self.diff))
                ScoreChartView(Self.scores)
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
        .skynetSheet(Localized.text("mobile.nav.account"), isPresented: $showsSheet) {
            SkynetText(Localized.text("errors.network"))
        }
    }
}

#Preview { BasePartsView() }
#endif
