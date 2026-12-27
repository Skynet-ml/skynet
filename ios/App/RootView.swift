import SkynetUI
import SwiftUI

/// The start screen. The tabs go here when the first feature needs them.
struct RootView: View {
    #if DEVELOPMENT
    @State private var showsBaseParts = false
    #endif

    var body: some View {
        VStack(spacing: 24) {
            Text(verbatim: "Skynet")
                .font(.largeTitle)
            #if DEVELOPMENT
            MeasurementButton()
            Button("Show the base parts") { showsBaseParts = true }
                .sheet(isPresented: $showsBaseParts) { BasePartsView() }
            #endif
            #if DEBUG
            RemoteKeyCheckButton()
            #endif
        }
    }
}
