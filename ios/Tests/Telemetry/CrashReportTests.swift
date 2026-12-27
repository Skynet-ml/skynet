import Foundation
import Testing
@testable import Skynet

private let prompt = "Write a poem about my sister"
private let token = "sk-test-" + String(repeating: "7", count: 12)
private let email = "person@example.com"

@Suite struct CrashReportTests {
    @Test func aCrashEventLeavesNoPromptTokenOrEmail() throws {
        let sent = CrashReporter.filteredSample(text: "\(prompt) \(token) \(email)")
        let json = String(decoding: try JSONSerialization.data(withJSONObject: sent), as: UTF8.self)
        for secret in [prompt, "poem", token, email] { #expect(!json.contains(secret)) }
        for useful in ["sendMessage()", "0x1000", "app_version", "com.skynetml.ios@1.0.0+1", "mach"] {
            #expect(json.contains(useful))
        }
    }

    @Test func onlyListedContextValuesStay() {
        let kept = CrashReportFilter.contexts([
            "device": ["model": "iPhone17,1", "name": email],
            "user info": ["prompt": prompt],
        ])
        #expect(kept.keys.sorted() == ["device"])
        #expect(kept["device"]?.keys.sorted() == ["model"])
    }

    @Test(arguments: ["EXC_BREAKPOINT", "SIGABRT", "NSInvalidArgumentException"])
    func aTypeNameStays(name: String) {
        #expect(CrashReportFilter.typeName(name) == name)
    }

    @Test(arguments: [prompt, token, email, "", String(repeating: "a", count: 65), nil])
    func otherTextInATypeNameGoes(name: String?) {
        #expect(CrashReportFilter.typeName(name) == "Crash")
    }
}
