import Foundation
import Testing

@testable import SkynetCore

struct RunSetupDraftTests {
    private func session(_ state: String) throws -> RunSetupSession {
        try RunSetupSession(["values": ["skynet.wizard.session.v1": #"{"state":\#(state)}"#]])
    }

    private func json(_ text: String) throws -> ChatJSON {
        try JSONDecoder().decode(ChatJSON.self, from: Data(text.utf8))
    }

    /// The names and the rules of the web form.
    @Test func theAgentReadsTheSetupAsInTheWebApp() throws {
        let pairs = try session(
            #"""
            {"meta":{"name":"Site","description":"","isPrivate":false},
            "task":{"objective":"Faster","background":"Old","repo":{"repository":" example/site ","branch":"main","commit":"0123abc"}},
            "inputs":{"mode":"pairs","sourceDatasetId":"data-1","stagedDatasetId":null,"cases":[],"rowCount":9,"columns":["q","a"],"inputFields":["q"],"expectedField":"a"},
            "optimizer":{"choice":"gepa","maxCostCents":700,"reflectionModel":{"name":"x","api_base":"https://models.example"}},
            "workspace":{"runCode":"","metricCode":"m","files":{"ascent.toml":"[run]","a.py":"a"},"filesBase":"0123","deleted":["b.py"]}}
            """#)
        // No model and no limit goes out, so no key and no endpoint of a model.
        let expected = try json(
            #"""
            {"job_name":"Site","is_private":false,"task_objective":"Faster","task_background":"Old","repo_provider":"github",
            "repository":"example/site","repo_branch":"0123abc","data_mode":"pairs","source_dataset_id":"data-1",
            "dataset_columns":["q","a"],"input_fields":["q"],"expected_field":"a","dataset_case_count":9,
            "optimizer_choice":"gepa","metric_code":"m","ascent_toml":"[run]","workspace_files":{"a.py":"a"},
            "workspace_deleted":["b.py"],"workspace_base":"0123"}
            """#)
        #expect(ChatJSON.object(pairs.agentFields) == expected)

        let folder = try session(
            #"""
            {"task":{"repo":{"localPath":"/home/ada/site","envClashes":["A","B"],"envChoices":{"A":"file"}}},
            "inputs":{"mode":"single","cases":[{"input":{}}],"rowCount":1},"workspace":{"filesBase":"0123"}}
            """#)
        #expect(
            try ChatJSON.object(folder.agentFields)
                == json(
                    #"{"repo_provider":"local","repo_path":"/home/ada/site","env_secret_clashes":["B"],"data_mode":"single","dataset_ready":true}"#
                ))
    }

    @Test func otherPartsKeepTheirMeaning() throws {
        let text = #"""
            {"account":"dana","newer":[1,1.0,-0.5,1e21,9007199254740991,0.1,true,false,null,"\u2028\ud83d\udc4b/é"],
            "state":{"optimizer":{"choice":"a","x":{}},"task":{"repo":{}},"unknown":{"deep":[[],{"0":0}]}}}
            """#
        let draft = try RunSetupDraftEdit.engine("b").apply(
            to: ["values": ["skynet.wizard.session.v1": text], "chat": ["id": "c"]])
        let saved = (draft["values"] as! [String: Any])["skynet.wizard.session.v1"] as! String
        #expect(try json(saved) == json(text.replacing(#""choice":"a""#, with: #""choice":"b""#)))
        // A flag must not become a number.
        #expect(try json(saved).object!["newer"]!.array![6] == .bool(true))
        #expect((draft["chat"] as? [String: String]) == ["id": "c"])
    }
}
