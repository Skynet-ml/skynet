import SwiftUI

/// The start screen. The tabs go here when the first feature needs them.
struct RootView: View {
    var body: some View {
        VStack(spacing: 24) {
            Text(verbatim: "Skynet")
                .font(.largeTitle)
            #if DEVELOPMENT
            MeasurementButton()
            #endif
            #if DEBUG
            RemoteKeyCheckButton()
            #endif
        }
    }
}
