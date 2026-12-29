#if DEVELOPMENT
import SkynetUI
import SwiftUI

/// Opens the measurement and the base parts. Only development builds have it.
struct DevelopmentMenu: View {
    @State private var showsBaseParts = false

    var body: some View {
        VStack(spacing: SpacingTokens.sm) {
            MeasurementButton()
            Button("Show the base parts") { showsBaseParts = true }
                .sheet(isPresented: $showsBaseParts) { BasePartsView() }
            #if DEBUG
            RemoteKeyCheckButton()
            #endif
        }
        .frame(maxWidth: .infinity)
    }
}
#endif
