import SkynetCore
import SwiftUI
import UIKit

@main
struct SkynetApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @State private var model: AppModel

    init() {
        CrashReporter.start()
        let model = AppModel(environment: .launch)
        AppDelegate.push = model.push
        _model = State(initialValue: model)
    }

    var body: some Scene {
        WindowGroup {
            RootView(model: model)
                .onOpenURL { CrashReporter.crashIfTest($0) }
        }
    }
}

extension AppEnvironment {
    @MainActor fileprivate static var launch: AppEnvironment {
        #if DEVELOPMENT
        if let fake = FakeServer.environment(arguments: ProcessInfo.processInfo.arguments) { return fake }
        #endif
        return .live
    }

    @MainActor private static var live: AppEnvironment {
        let configuration = AppConfiguration.current
        let transport = URLSessionTransport(baseURL: configuration.apiBaseURL)
        let session = PhoneSession(
            transport: transport,
            store: KeychainTokenStore(service: Bundle.main.bundleIdentifier ?? configuration.urlScheme),
            install: UserDefaultsInstallMarker()
        )
        let client = PhoneClient(redirectURI: configuration.signInRedirect, deviceName: UIDevice.current.name)
        return AppEnvironment(
            transport: transport,
            session: session,
            makeSignInFlow: { SignInFlow(transport: transport, session: session, client: client) },
            appVersion: Bundle.main.shortVersion
        )
    }
}
