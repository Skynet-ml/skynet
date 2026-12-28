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

    private static let exportStart = "/account/export/start?format=json"
    private static let exportStatus = "/account/export/status"
    private static let exportFile = "https://files.example.com/export?signature=1"

    private func exportServer(start: String, status: String) async {
        await launch.server.set(Self.exportStart, 202, start)
        await launch.server.set(Self.exportStatus, 200, status)
        await launch.server.set("/account/export/link", 200, #"{"url": "\#(Self.exportFile)"}"#)
        await launch.server.set(Self.exportFile, 200, #"{"account": 1}"#)
    }

    private func exportCalls() async -> [String] {
        await launch.server.paths.filter { $0.contains("export") }
    }

    @Test func anOlderExportDoesNotReplaceANewerOne() async throws {
        let ready = #"{"state": "ready", "format": "json"}"#
        try await signedIn { session in
            await exportServer(start: ready, status: ready)
            await launch.server.hold(Self.exportFile)
            let export = AccountExportModel(client: session.client)
            let first = Task { await export.load() }
            await launch.server.waitForHeld(Self.exportFile, 1)
            let second = Task { await export.load() }
            await launch.server.waitForHeld(Self.exportFile, 2)
            await launch.server.answer(Self.exportFile, call: 1, (200, "new"))
            await second.value
            await launch.server.answer(Self.exportFile, call: 0, nil)
            await first.value
            #expect(export.file == Data("new".utf8))
            #expect(export.failure == nil)
        }
    }

    @Test func theExportWaitsForTheBuildAndStaysInMemory() async throws {
        try await signedIn { session in
            await exportServer(
                start: #"{"state": "building", "format": "json"}"#, status: #"{"state": "ready", "format": "json"}"#)
            let export = AccountExportModel(client: session.client, pollInterval: .milliseconds(1))
            await export.load()
            #expect(export.failure == nil)
            #expect(export.file == Data(#"{"account": 1}"#.utf8))
            #expect(
                await exportCalls() == [
                    Self.exportStart, Self.exportStatus, "/account/export/link", Self.exportStatus, Self.exportFile,
                ])
        }
    }

    @Test func aRetryAfterALostConnectionContinuesTheBuild() async throws {
        try await signedIn { session in
            await exportServer(
                start: #"{"state": "building", "format": "json"}"#, status: #"{"state": "ready", "format": "json"}"#)
            await launch.server.drop(Self.exportFile)
            let export = AccountExportModel(client: session.client, pollInterval: .milliseconds(1))
            await export.load()
            #expect(export.failure == .offline)
            await launch.server.set(Self.exportFile, 200, "file")
            await export.load()
            #expect(export.file == Data("file".utf8))
            #expect(await exportCalls().filter { $0 == Self.exportStart }.count == 1)
        }
    }

    @Test func aFailedBuildIsAnErrorAndARetryStartsANewOne() async throws {
        try await signedIn { session in
            await exportServer(
                start: #"{"state": "building", "format": "json"}"#, status: #"{"state": "failed", "format": "json"}"#)
            let export = AccountExportModel(client: session.client, pollInterval: .milliseconds(1))
            await export.load()
            #expect(export.failure == .server)
            #expect(export.file == nil)
            await export.load()
            #expect(await exportCalls().filter { $0 == Self.exportStart }.count == 2)
        }
    }

    @Test func anExportOfAnotherFormatIsNotTheFileOfThePhone() async throws {
        try await signedIn { session in
            await exportServer(start: "{}", status: #"{"state": "ready", "format": "csv"}"#)
            await launch.server.hold(Self.exportStart)
            let export = AccountExportModel(client: session.client, pollInterval: .milliseconds(1))
            let load = Task { await export.load() }
            await launch.server.waitForHeld(Self.exportStart, 1)
            await launch.server.answer(Self.exportStart, call: 0, (202, #"{"state": "building", "format": "csv"}"#))
            await launch.server.waitForHeld(Self.exportStart, 2)
            await launch.server.set(Self.exportStatus, 200, #"{"state": "ready", "format": "json"}"#)
            await launch.server.answer(Self.exportStart, call: 1, (202, #"{"state": "ready", "format": "json"}"#))
            await load.value
            #expect(export.file == Data(#"{"account": 1}"#.utf8))
        }
    }

    @Test func aRetryAfterTheFileExpiredStartsANewBuild() async throws {
        let ready = #"{"state": "ready", "format": "json"}"#
        try await signedIn { session in
            await exportServer(start: ready, status: ready)
            await launch.server.drop(Self.exportFile)
            let export = AccountExportModel(client: session.client, pollInterval: .milliseconds(1))
            await export.load()
            #expect(export.failure == .offline)
            await launch.server.set(Self.exportFile, 200, "file")
            await launch.server.set(Self.exportStatus, 200, #"{"state": "none"}"#)
            await launch.server.hold(Self.exportStart)
            let retry = Task { await export.load() }
            await launch.server.waitForHeld(Self.exportStart, 1)
            await launch.server.set(Self.exportStatus, 200, ready)
            await launch.server.answer(Self.exportStart, call: 0, (202, ready))
            await retry.value
            #expect(export.file == Data("file".utf8))
        }
    }

    @Test func aLinkToAnotherFormatIsNotTheFileOfThePhone() async throws {
        try await signedIn { session in
            await exportServer(
                start: #"{"state": "ready", "format": "json"}"#, status: #"{"state": "ready", "format": "csv"}"#)
            let export = AccountExportModel(client: session.client)
            await export.load()
            #expect(export.failure == .server)
            #expect(export.file == nil)
            #expect(await !exportCalls().contains(Self.exportFile))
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
