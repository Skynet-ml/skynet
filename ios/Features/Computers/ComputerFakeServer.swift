#if DEBUG
import SkynetCore

/// The computer inside the app for the smoke test. `Features/Chat/ChatFakeServer.swift` gives it the requests.
///
/// It has one chat, with a command that waits for an approval.
enum ComputerFakeServer {
    static let code = "00000000000000000000000000"
    static let command = "rm -rf build"

    static func make() -> SoftwareComputer? {
        try? SoftwareComputer(
            name: "Studio", account: "person@example.com", code: code,
            limits: """
                {"all_chats":true,"folders":[{"folder_id":"web","name":"web"}],"highest_mode":"supervised",\
                "groups":[],"session_approval":false}
                """
        ) { command, computer in
            switch command.type {
            case "chats.follow_list": return #"{"snapshot":{"chats":[\#(chat)]}}"#
            case "chats.follow":
                return #"{"snapshot":\#(command.chatID == "new" ? newSnapshot : snapshot)}"#
            case "new_chat.capabilities": return capabilities
            case "new_chat.start": return #"{"chat_id":"new","turn_id":"turn"}"#
            case "chats.approve":
                try? await computer.sendEvents([
                    #"{"type":"chat.answered","chat_id":"chat","event_id":"log:1","call_id":"call","device":"iPhone","#
                        + #""expired":false}"#,
                    #"{"type":"chat.event","chat_id":"chat","event_id":"log:2","data":"#
                        + #""{\"event\":\"message_patch\",\"data\":{\"chunk\":\"The build folder is gone.\"}}"}"#,
                ])
                return "{}"
            default: return "{}"
            }
        }
    }

    private static let capabilities = """
        {"computer":{"computer_id":"computer","name":"Studio","platform":"mac","app_version":"1.0.0","sandbox":"on"},\
        "clis":[],"models":[{"model":"agent","label":"Agent","paid_by":"skynet_credit","efforts":[],"fast":false,\
        "permission_modes":["supervised"],"plan_mode":false}],"models_state":"ready","accounts":[],"saved_keys":[],\
        "repositories":[],"limits":{"all_chats":true,"folders":[{"folder_id":"web","name":"web"}],\
        "highest_mode":"supervised","groups":[],"session_approval":false},"default_model":"agent"}
        """

    private static let chat = """
        {"chat_id":"chat","title":"Clean the build","state":"needs_you","updated_at":1,"folder_id":"web",\
        "folder_path":""}
        """

    private static let newSnapshot = """
        {"chat":{"chat_id":"new","title":"Greeting","state":"idle","updated_at":2,"folder_id":"web"},\
        "log_id":"new-log","messages":[{"message_id":"1",\
        "data":"{\\"role\\":\\"assistant\\",\\"content\\":\\"Hello from Studio\\"}"}],"has_older":false,"approvals":[],\
        "questions":[],"queue":{"held":false,"messages":[]},"permission_mode":"supervised","plan_mode":false,\
        "fast":false,"last_event_id":"new-log:0"}
        """

    private static let snapshot = """
        {"chat":\(chat),"log_id":"log","messages":[{"message_id":"1",\
        "data":"{\\"role\\":\\"user\\",\\"content\\":\\"Clean up\\"}"}],"has_older":false,\
        "approvals":[{"turn_id":"turn","call_id":"call","kind":"command","tool":"bash","title":"","detail":"",\
        "reason":"","arguments":"\(command)","folder_id":"web","folder_name":"web","choices":["allow","deny"],\
        "session_warning":"","complete":true}],"questions":[],"queue":{"held":false,"messages":[]},\
        "permission_mode":"supervised","plan_mode":false,"fast":false,"last_event_id":"log:0",\
        "turn":{"turn_id":"turn","started_at":1000,"data":"{\\"events\\":[]}"}}
        """
}
#endif
