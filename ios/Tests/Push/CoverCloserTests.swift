import Observation
import SkynetUI
import SwiftUI
import Testing
import UIKit

/// The sheets of the app on a real window: a new screen must not stay below an old sheet.
@MainActor @Suite(.serialized) struct CoverCloserTests {
    enum Cover: CaseIterable {
        case sheet, dialog
    }

    @MainActor @Observable final class Shell {
        var tab = 0
        var openedTargets = 0
        var showsSheet = false
        var showsDialog = false

        func isShown(_ cover: Cover) -> Bool { cover == .sheet ? showsSheet : showsDialog }
        func show(_ cover: Cover) { if cover == .sheet { showsSheet = true } else { showsDialog = true } }
    }

    private struct Tabs: View {
        @Bindable var shell: Shell

        var body: some View {
            TabView(selection: $shell.tab) {
                Tab("One", systemImage: "circle", value: 0) {
                    NavigationStack {
                        Text(verbatim: "One")
                            .skynetSheet("Sheet", isPresented: $shell.showsSheet) { Text(verbatim: "Content") }
                            .confirmationDialog(Text(verbatim: "Dialog"), isPresented: $shell.showsDialog) {
                                Button("Yes") {}
                            }
                            .closesForNewScreen($shell.showsDialog)
                    }
                }
                Tab("Two", systemImage: "circle", value: 1) { Text(verbatim: "Two") }
            }
            .closesCovers(shell.openedTargets)
        }
    }

    /// The same order as `AppSession.open`. Tab 0 is the open tab.
    @Test(arguments: Cover.allCases, [0, 1])
    func aNewScreenClosesTheCover(cover: Cover, tab: Int) async throws {
        let shell = Shell()
        let scene = try #require(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: scene)
        window.rootViewController = UIHostingController(rootView: Tabs(shell: shell))
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await Task.sleep(for: .milliseconds(200))

        shell.show(cover)
        #expect(await pushEventually { window.rootViewController?.presentedViewController != nil })
        shell.openedTargets += 1
        shell.tab = tab
        #expect(await pushEventually { window.rootViewController?.presentedViewController == nil })
        #expect(!shell.isShown(cover))
        #expect(shell.tab == tab)

        // It opens again, and only a new screen closes it.
        shell.tab = 0
        try await Task.sleep(for: .milliseconds(200))
        shell.show(cover)
        #expect(await pushEventually { window.rootViewController?.presentedViewController != nil })
        #expect(shell.isShown(cover))
    }
}
