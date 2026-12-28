import Foundation
import Testing
@testable import SkynetCore

@Suite struct AppVersionTests {
    private let server = FakeServer()

    @Test(arguments: [
        ("1.9.0", "1.10.0", true),
        ("1.2.3", "2.0.0", true),
        ("1.2", "1.2.1", true),
        ("1.2", "1.2.0", false),
        ("1.2.3", "1.2.3", false),
        ("2.0.0", "1.9.9", false),
        ("development", "1.0.0", nil),
    ] as [(String, String, Bool?)])
    func onlyALowerVersionNeedsAnUpdate(installed: String, minimum: String, isRequired: Bool?) async {
        await server.set(minimumVersion: minimum)
        #expect(await MinimumVersionCheck(transport: server).updateIsRequired(installed: installed) == isRequired)
    }

    @Test func noMinimumRefusesNoVersion() async {
        #expect(await MinimumVersionCheck(transport: server).updateIsRequired(installed: "0.0.1") == false)
    }

    @Test(arguments: [
        .requestIsLost,
        .answer(500, #"{"minimum_version": "9.0.0"}"#),
        .answer(200, "<html>"),
        .answer(200, #"{"minimum_version": "latest"}"#),
        .answer(200, #"{"minimum_version": 9}"#),
        .answer(200, "{}"),
    ] as [FakeServer.Fault])
    func aFailedCheckTellsNothing(fault: FakeServer.Fault) async {
        await server.fail("/mobile/config", fault)
        #expect(await MinimumVersionCheck(transport: server).updateIsRequired(installed: "0.0.1") == nil)
    }

    @Test(arguments: ["", ".", "1.", "1..2", "1.2.3.4", "-1.0", "1.2b", "v1", "٢.0", "99999999999999999999.0"])
    func aMalformedVersionIsRefused(text: String) {
        #expect(AppVersion(text) == nil)
    }
}
