import SwiftUI

@main
struct SkynetApp: App {
    init() { CrashReporter.start() }

    var body: some Scene {
        WindowGroup {
            RootView()
                .onOpenURL { CrashReporter.crashIfTest($0) }
        }
    }
}
