import Foundation
import Testing

@testable import SkynetCore

/// The Swift side of `contracts/run-setup/patch-cases.json`. The web tests read the same file.
struct RunSetupPatchTests {
    struct Case: CustomTestStringConvertible, Sendable {
        let name: String
        let json: ChatJSON
        var testDescription: String { name }
    }

    static let contract: ChatJSON = {
        let file = (0..<7).reduce(URL(filePath: #filePath)) { url, _ in url.deletingLastPathComponent() }
            .appending(path: "contracts/run-setup/patch-cases.json")
        return try! JSONDecoder().decode(ChatJSON.self, from: Data(contentsOf: file))
    }()
    static let cases = contract["cases"]!.array!.map { Case(name: $0["name"]!.string!, json: $0) }

    @Test(arguments: cases) func aPatchChangesTheSetupAsInTheWebApp(_ item: Case) throws {
        let json = item.json
        let new = Self.contract["new_session"]!
        let stored = json["stored"]!.string.map { Self.changed(new, Self.contract["sessions"]![$0]!) }
        let phone = json["phone"]
        let expected = Self.changed(stored ?? new, (phone ?? json)["changes"]!)

        // The text goes through the same steps as in the app.
        var session = RunSetupSession(newFor: " Dana ")
        if let stored {
            let text = String(decoding: try JSONEncoder().encode(["state": stored]), as: UTF8.self)
            session = try RunSetupSession(["values": ["skynet.wizard.session.v1": text]])
        }
        var setup = RunSetupState(session.state)
        for (index, result) in json["results"]!.array!.enumerated() {
            setup.apply(
                RunSetupPatch(id: "\(index)", turnBegan: nil, fields: result["wizard_state"]!.object!))
        }
        session.state = setup.json
        let values = try session.draft()["values"] as! [String: Any]
        let text = values["skynet.wizard.session.v1"] as! String
        let saved = try JSONDecoder().decode(ChatJSON.self, from: Data(text.utf8))
        #expect(saved["state"] == expected)
        #expect(setup.unsaved.map(Self.name) == (phone?["left_out"]!.array ?? []).map(\.string))
        #expect(FakeDraftServer.phoneMayWrite(setup.json, over: stored?.any as? [String: Any]))
        if stored == nil { #expect(saved["account"] == .string("dana")) }
    }

    @Test(arguments: contract["agent_state"]!["sessions"]!.object!.keys.sorted())
    func theAgentReadsTheSetupAsInTheWebApp(_ name: String) throws {
        let new = Self.contract["new_session"]!
        let stored = name == "new" ? new : Self.changed(new, Self.contract["sessions"]![name]!)
        let text = String(decoding: try JSONEncoder().encode(["state": stored]), as: UTF8.self)
        let fields = try RunSetupSession(["values": ["skynet.wizard.session.v1": text]]).agentFields
        #expect(ChatJSON.object(fields) == Self.contract["agent_state"]!["sessions"]![name]!)
        // No model goes out, so no key and no endpoint of a model.
        #expect(!"\(fields)".contains("models.example"))
    }

    @Test func eachFieldHasACase() {
        let fields = Self.contract["fields"]!
        let known = Set(
            fields["applied"]!.array!.compactMap(\.string) + fields["left_out"]!.object!.keys
                + fields["not_stored"]!.object!.keys)
        let used = Self.cases.flatMap { $0.json["results"]!.array!.flatMap { $0["wizard_state"]!.object!.keys } }
        #expect(known == Set(used))
    }

    @Test func otherPartsKeepTheirMeaning() throws {
        let text = #"""
            {"account":"dana","newer":[1,1.0,-0.5,1e21,9007199254740991,0.1,true,false,null,"\u2028\ud83d\udc4b/é"],
            "state":{"meta":{"name":"a","x":{}},"unknown":{"deep":[[],{"0":0}]}}}
            """#
        var session = try RunSetupSession(["values": ["skynet.wizard.session.v1": text], "chat": ["id": "c"]])
        var setup = RunSetupState(session.state)
        setup.apply(RunSetupPatch(id: "1", turnBegan: nil, fields: ["job_name": .string("b")]))
        session.state = setup.json
        let draft = try session.draft()
        let saved = (draft["values"] as! [String: Any])["skynet.wizard.session.v1"] as! String
        let expected = text.replacing(#""name":"a""#, with: #""name":"b""#)
        func read(_ text: String) throws -> ChatJSON {
            try JSONDecoder().decode(ChatJSON.self, from: Data(text.utf8))
        }
        #expect(try read(saved) == read(expected))
        // A flag must not become a number.
        #expect(try read(saved)["newer"]!.array![6] == .bool(true))
        #expect((draft["chat"] as? [String: String]) == ["id": "c"])
    }

    private static func name(_ unsaved: RunSetupUnsaved) -> String {
        switch unsaved {
        case .dataset: "staged_dataset_id"
        case .deletedFiles: "workspace_deleted"
        case .file(let path): "workspace_files|\(path)"
        case .newRepository: "repo_created_by_skynet"
        case .model: "reflection_model_config"
        }
    }

    private static func changed(_ state: ChatJSON, _ changes: ChatJSON) -> ChatJSON {
        changes.array!.reduce(state) { state, change in
            set(state, change["path"]!.array!.map { $0.string! }[...], change["removed"] == nil ? change["value"] : nil)
        }
    }

    private static func set(_ json: ChatJSON, _ path: ArraySlice<String>, _ value: ChatJSON?) -> ChatJSON {
        var object = json.object!
        let name = path.first!
        if path.count == 1 {
            object[name] = value
        } else {
            object[name] = set(object[name] ?? .object([:]), path.dropFirst(), value)
        }
        return .object(object)
    }
}

extension ChatJSON {
    fileprivate subscript(name: String) -> ChatJSON? { object?[name] }
}
