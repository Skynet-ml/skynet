import Foundation
import Testing

@testable import SkynetCore

@MainActor
struct GitHubConnectionTests {
    let server = FakeSetupServer()
    let sheet = FakeSheet()

    private func model(scheme: String = "skynet-ios-staging") -> GitHubConnectModel {
        server.isGitHubConnected = false
        return GitHubConnectModel(
            connection: server, callback: GitHubCallback(urlScheme: scheme)!, sheet: sheet)
    }

    private func returns(_ address: String) {
        sheet.answer = { _ in URL(string: address) }
    }

    @Test(arguments: [("skynet-ios", "ios"), ("skynet-ios-staging", "ios-staging")])
    func eachVariantNamesItsOwnClient(scheme: String, client: String) async throws {
        returns("\(scheme)://connectors/callback?state=state-1&code=abc")
        let model = model(scheme: scheme)
        await model.signIn()
        #expect(model.state.isConnected == true)
        #expect(sheet.opened.map(\.scheme) == [scheme])
        let start = try SetupJSON(data: server.sent("POST /connectors/github/oauth/start")[0].body!)
        #expect(start.object?.count == 1)
        #expect(start["client"].string == client)
        let finish = try SetupJSON(data: server.sent("POST /connectors/github/oauth/finish")[0].body!)
        #expect(finish["state"].string == "state-1")
        #expect(finish["code"].string == "abc")
    }

    @Test func anUnknownSchemeHasNoCallback() {
        #expect(GitHubCallback(urlScheme: "https") == nil)
    }

    @Test func theFragmentWithTheWebNamesAlsoWorks() async {
        returns("skynet-ios-staging://connectors/callback#oauth_flow=connector%3Agithub&oauth_state=state-1&oauth_code=a%2Bb")
        let model = model()
        await model.signIn()
        #expect(model.state.isConnected == true)
    }

    @Test func aClosedSheetOffersACheckAndSendsNothing() async {
        let model = model()
        await model.signIn()
        #expect(model.state.notice == .cancelled)
        #expect(model.state.offersCheck)
        #expect(!model.state.isBusy)
        #expect(server.sent("POST /connectors/github/oauth/finish").isEmpty)
    }

    @Test func aClosedSheetAfterAnInstallIsConnected() async {
        sheet.answer = { [server] _ in
            server.isGitHubConnected = true
            return nil
        }
        let model = model()
        await model.signIn()
        #expect(model.state.isConnected == true)
        #expect(model.state.notice == nil)
    }

    @Test(arguments: [
        "skynet-ios://connectors/callback?state=state-1&code=abc",
        "https://connectors/callback?state=state-1&code=abc",
        "skynet-ios-staging://link/callback?state=state-1&code=abc",
        "skynet-ios-staging://connectors/callback/more?state=state-1&code=abc",
        "skynet-ios-staging://connectors/?state=state-1&code=abc",
        "skynet-ios-staging://me@connectors/callback?state=state-1&code=abc",
        "skynet-ios-staging://connectors/callback?state=other&code=abc",
        "skynet-ios-staging://connectors/callback?state=state-1&state=other&code=abc",
        "skynet-ios-staging://connectors/callback?state=state-1&code=abc#oauth_code=other",
    ])
    func aForeignCallbackIsNotUsed(address: String) async {
        returns(address)
        let model = model()
        await model.signIn()
        #expect(model.state.notice == .wrongAnswer)
        #expect(model.state.isConnected != true)
        #expect(server.sent("POST /connectors/github/oauth/finish").isEmpty)
    }

    @Test func aRefusalOnGitHubIsNotAnError() async {
        returns("skynet-ios-staging://connectors/callback?state=state-1&error=access_denied")
        let model = model()
        await model.signIn()
        #expect(model.state.notice == .declined)
    }

    @Test(arguments: ["", "?code=abc&installation_id=1&setup_action=install"])
    func anInstallWithNoStateAsksTheServer(query: String) async {
        returns("skynet-ios-staging://connectors/callback\(query)")
        let model = model()
        await model.signIn()
        #expect(model.state.notice == .notConnectedYet)
        #expect(model.state.offersCheck)
        #expect(server.sent("POST /connectors/github/oauth/finish").isEmpty)

        await model.check()
        #expect(model.state.notice == .notConnectedYet)
        server.isGitHubConnected = true
        await model.check()
        #expect(model.state.isConnected == true)
        #expect(!model.state.offersCheck)
    }

    @Test func aLostFinishIsNotSentAgain() async {
        returns("skynet-ios-staging://connectors/callback?state=state-1&code=abc")
        server.losesReply = { $0.target.hasSuffix("/finish") }
        let model = model()
        await model.signIn()
        #expect(model.state.isConnected == true)
        #expect(server.sent("POST /connectors/github/oauth/finish").count == 1)
    }

    @Test func anExpiredLinkIsNotConnected() async {
        let model = model()
        server.isGitHubConnected = true
        server.gitHubStatus = "invalid"
        await model.check()
        #expect(model.state.isConnected == false)
        #expect(model.state.isExpired)
    }

    @Test func anAddressWithNoStateDoesNotOpen() async {
        server.gitHubState = ""
        let model = model()
        await model.signIn()
        #expect(sheet.opened.isEmpty)
        #expect(model.state.notice == .failed(.other(status: nil)))
    }

    @Test func aLateCheckDoesNotReplaceTheSignIn() async {
        returns("skynet-ios-staging://connectors/callback?state=state-1&code=abc")
        let model = model()
        let gate = SetupGate()
        server.intercept = { request in
            guard request.target == "/connectors" else { return nil }
            await gate.pass()
            return .ok(["connectors": [["provider": "github", "connected": false]]])
        }
        let check = Task { await model.check() }
        await setupEventually("the check is on its way") { gate.isReached }
        await model.signIn()
        gate.open()
        await check.value
        #expect(model.state.isConnected == true)
    }

    // MARK: Disconnect

    private func openRuns(_ rows: [String: [String]]) {
        server.intercept = { request in
            guard request.target.hasPrefix("/optimizations?") else { return nil }
            let ids = rows[query(request, "status")!] ?? []
            let offset = Int(query(request, "offset")!)!
            #expect(query(request, "username") == "dana")
            return .ok([
                "total": ids.count,
                "items": ids.dropFirst(offset).prefix(50).map { ["optimization_id": $0, "name": "Run \($0)"] },
            ])
        }
    }

    @Test func disconnectNamesTheRunsThatNeedIt() async {
        openRuns(["running": (0..<60).map { "r\($0)" }, "paused": ["p", "r1"]])
        let model = GitHubDisconnectModel(connection: server, me: "dana")
        await model.ask()
        guard case .ready(let runs) = model.state.prompt else {
            Issue.record("no list")
            return
        }
        #expect(runs.count == 61)
        #expect(runs.last == RunSetupOpenRun(id: "p", name: "Run p"))
        #expect(server.isGitHubConnected)
        await model.confirm()
        #expect(model.state.isDisconnected)
        #expect(!server.isGitHubConnected)
    }

    @Test func disconnectSaysWhenTheRunsAreNotKnown() async {
        server.intercept = { $0.target.hasPrefix("/optimizations?") ? .error(500, "x") : nil }
        let model = GitHubDisconnectModel(connection: server, me: "dana")
        await model.ask()
        #expect(model.state.prompt == .runsUnknown)
        model.dismiss()
        await model.confirm()
        #expect(server.isGitHubConnected)
    }

    @Test func aLostDisconnectReadsTheConnection() async {
        openRuns([:])
        server.losesReply = { $0.method == .delete }
        let model = GitHubDisconnectModel(connection: server, me: "dana")
        await model.ask()
        #expect(model.state.prompt == .ready(runs: []))
        await model.confirm()
        #expect(model.state.isDisconnected)
        #expect(model.state.problem == nil)
    }

    @Test func aFailedDisconnectStaysConnected() async {
        openRuns([:])
        let model = GitHubDisconnectModel(connection: server, me: "dana")
        await model.ask()
        server.isOnline = false
        await model.confirm()
        #expect(!model.state.isDisconnected)
        #expect(model.state.problem == .noConnection)
    }
}
