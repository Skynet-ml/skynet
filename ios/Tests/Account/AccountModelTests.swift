import Foundation
import SkynetCore
import Testing
@testable import Skynet

@MainActor @Suite struct AccountModelTests {
    private let launch = Launch()

    private func signedIn(_ body: (AppSession) async throws -> Void) async throws {
        try await launch.run {
            try await launch.signIn()
            try await body(launch.model.signedIn!)
        }
    }

    @Test func theBalanceIsANumberInTheFormatOfThePhone() async throws {
        try await signedIn { session in
            #expect(session.balance.text(locale: Locale(identifier: "en_US")) == nil)
            await session.balance.load()
            #expect(session.balance.text(locale: Locale(identifier: "en_US")) == "$12.34")
        }
    }

    @Test func anEmptyBalanceIsAStateAndNotAnError() async throws {
        try await signedIn { session in
            await launch.server.set("/billing/wallet", 200, #"{"balance_cents": 0}"#)
            await session.balance.load()
            #expect(session.balance.state == .empty)
            #expect(session.balance.failure == nil)
        }
    }

    @Test func aFailedLoadKeepsTheLastNumber() async throws {
        try await signedIn { session in
            await session.balance.load()
            await launch.server.drop("/billing/wallet")
            await session.balance.load()
            #expect(session.balance.failure == .offline)
            #expect(session.balance.state != .unknown)
        }
    }

    @Test(arguments: [(200, #"{"balance_cents": 1}"#), nil] as [(Int, String)?])
    func anOlderBalanceDoesNotReplaceANewerOne(older: (Int, String)?) async throws {
        let path = "/billing/wallet"
        try await signedIn { session in
            await launch.server.hold(path)
            let first = Task { await session.balance.load() }
            await launch.server.waitForHeld(path, 1)
            let second = Task { await session.balance.load() }
            await launch.server.waitForHeld(path, 2)
            await launch.server.answer(path, call: 1, (200, #"{"balance_cents": 200}"#))
            await second.value
            await launch.server.answer(path, call: 0, older)
            await first.value
            #expect(session.balance.state == .available(2))
            #expect(session.balance.failure == nil)
        }
    }

    @Test func anOlderExportDoesNotReplaceANewerOne() async throws {
        let path = "/account/export?format=json"
        try await signedIn { session in
            await launch.server.hold(path)
            let export = AccountExportModel(client: session.client)
            let first = Task { await export.load() }
            await launch.server.waitForHeld(path, 1)
            let second = Task { await export.load() }
            await launch.server.waitForHeld(path, 2)
            await launch.server.answer(path, call: 1, (200, "new"))
            await second.value
            await launch.server.answer(path, call: 0, nil)
            await first.value
            #expect(export.file == Data("new".utf8))
            #expect(export.failure == nil)
        }
    }

    @Test func aRefusedRefreshIsNotAMissingNetwork() async throws {
        try await signedIn { session in
            await launch.server.set("/billing/wallet", 401, #"{"code": "desktop.token_expired"}"#)
            await launch.server.set("/desktop/link/token", 503, "{}")
            await session.balance.load()
            #expect(session.balance.failure == .server)
            #expect(session.balance.failure?.textKey == "errors.server")
        }
    }

    @Test func theExportStaysInMemory() async throws {
        try await signedIn { session in
            let export = AccountExportModel(client: session.client)
            await export.load()
            #expect(export.failure == .offline)
            await launch.server.set("/account/export?format=json", 200, #"{"account": 1}"#)
            await export.load()
            #expect(export.failure == nil)
            #expect(export.file == Data(#"{"account": 1}"#.utf8))
        }
    }

    @Test func activeRunsStopTheDeletionAndOfferTheRunsTab() async throws {
        try await signedIn { session in
            await launch.server.set("/account/delete", 409, #"{"code": "accounts.deletion_runs_active"}"#)
            let deletion = AccountDeletionModel(client: session.client)
            await deletion.sendCode()
            await deletion.submitCode("123456")
            #expect(deletion.state.failure?.opensRuns == true)
            #expect(deletion.state.failure?.textKey == "mobile.delete_account.runs_active")
            #expect(launch.model.screen == .tabs)
        }
    }

    @Test func aDeletedAccountGoesToSignIn() async throws {
        try await signedIn { session in
            await launch.server.set("/account/delete", 200, #"{"deleted_rows": 1, "anonymized_rows": 0}"#)
            let deletion = AccountDeletionModel(client: session.client)
            await deletion.sendCode()
            await deletion.submitCode("123456")
            try await launch.wait { launch.model.screen == .signIn }
            #expect(launch.model.notice == .accountDeleted)
        }
    }
}
