#if canImport(UIKit)
import SwiftUI

// A tap on a notification changes the screen below a sheet, and the person would still see the old sheet.

extension EnvironmentValues {
    @Entry fileprivate var closedCovers = 0
}

extension View {
    /// Closes each cover inside this view when `count` changes: the ones with `closesForNewScreen`, and a page of the
    /// browser. Set it on the root, above the sheets.
    public func closesCovers(_ count: Int) -> some View {
        environment(\.closedCovers, count)
            .onChange(of: count) { ContentBrowser.close() }
    }

    /// Lets `closesCovers` end a sheet, an alert, a dialog or a picker. `skynetSheet` has it already.
    /// Put it on the view that shows the cover.
    public func closesForNewScreen(_ isPresented: Binding<Bool>) -> some View {
        modifier(CoverCloser(isPresented: isPresented))
    }
}

private struct CoverCloser: ViewModifier {
    @Binding var isPresented: Bool
    @Environment(\.closedCovers) private var closedCovers

    func body(content: Content) -> some View {
        content.onChange(of: closedCovers) {
            if isPresented { isPresented = false }
        }
    }
}
#endif
