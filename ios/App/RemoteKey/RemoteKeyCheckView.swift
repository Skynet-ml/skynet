#if DEBUG
import SkynetCore
import SwiftUI

/// Opens the check of the keys. A release build does not have it.
struct RemoteKeyCheckButton: View {
    @State private var isOpen = false

    var body: some View {
        Button { isOpen = true } label: { Text(verbatim: "Check the remote control keys") }
            .sheet(isPresented: $isOpen) { RemoteKeyCheckView() }
    }
}

/// Makes both Secure Enclave keys and signs one test text with each.
///
/// The command that checks the result is in `contracts/remote-control/README.md`.
struct RemoteKeyCheckView: View {
    private static let text = Data("skynet-remote TEST ONLY key check".utf8)

    @State private var lines: [String] = []

    var body: some View {
        List {
            Button { run() } label: { Text(verbatim: "Make both keys and sign") }
            ForEach(lines, id: \.self) { line in
                Text(verbatim: line)
                    .font(.footnote.monospaced())
                    .textSelection(.enabled)
            }
        }
    }

    private func run() {
        lines = []
        Task {
            do {
                let deviceKey = try SecureEnclaveDeviceKey()
                lines.append("device \(hex(deviceKey.publicKey)) \(hex(try await deviceKey.signature(for: Self.text)))")
                let commandKey = try SecureEnclaveCommandKey()
                try await commandKey.open(reason: "Check the command key")
                let signature = try await commandKey.signature(for: Self.text)
                await commandKey.end()
                lines.append("command \(hex(commandKey.publicKey)) \(hex(signature))")
            } catch {
                lines.append("error \(error)")
            }
        }
    }

    private func hex(_ data: Data) -> String {
        data.map { String(format: "%02x", $0) }.joined()
    }
}
#endif
