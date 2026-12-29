import Foundation
import SkynetCore

/// The `terminal` part of `protocol.schema.json`.
enum ComputerTerminalWire {
    /// The fields of all `terminal` commands. A field that is `nil` does not go out.
    struct Command: Encodable {
        var terminalID: String?
        var folderID: String?
        var shellID: String?
        var columns: Int?
        var rows: Int?
        var position: Int?
        var data: String?

        enum CodingKeys: String, CodingKey {
            case terminalID = "terminal_id"
            case folderID = "folder_id"
            case shellID = "shell_id"
            case columns, rows, position, data
        }
    }

    struct List: Decodable {
        struct Terminal: Decodable {
            let id: String
            let folderName: String
            let ended: String?

            enum CodingKeys: String, CodingKey {
                case id = "terminal_id"
                case folderName = "folder_name"
                case ended
            }
        }

        let terminals: [Terminal]
    }

    /// The answer of `terminal.open` and `terminal.follow`, and the event `terminal.output`.
    struct Output: Decodable {
        let terminalID: String
        let shellID: String
        /// The position after `data`. It counts Unicode code points.
        let position: Int
        let data: String
        /// The number of code points before `data` that the computer left out.
        let skipped: Int
        /// After a gap: the modes that programs set before `data`.
        let modes: String?

        var start: Int { position - data.unicodeScalars.count }

        enum CodingKeys: String, CodingKey {
            case terminalID = "terminal_id"
            case shellID = "shell_id"
            case position, data, skipped, modes
        }
    }

    enum Update {
        case output(Output)
        case ended(ComputerTerminalEnd)
    }

    static func update(_ body: Data) throws -> Update {
        struct Event: Decodable {
            let type: String?
            let reason: String?
        }
        let event = try JSONDecoder().decode(Event.self, from: body)
        if event.type == "terminal.ended" { return .ended(ComputerTerminalEnd(event.reason)) }
        return .output(try JSONDecoder().decode(Output.self, from: body))
    }

    /// The error that the terminal shows. The command key can close after the check of the phone.
    static func error(_ error: any Error) -> any Error {
        guard let failure = error as? RelayFailure else { return ComputerTerminalError.answerLost }
        return switch failure {
        case .answerLost, .badEvent, .eventExpired, .sessionEnded: ComputerTerminalError.answerLost
        case .locked: UnlockFailure.cancelled
        case .limit: ComputerTerminalError.refused(.tooFast)
        case .refused("result_unknown", _), .refused("in_progress", _): ComputerTerminalError.answerLost
        case .refused("not_allowed", _): ComputerTerminalError.refused(.notAllowed)
        case .refused("not_found", _), .refused(_, "ended"): ComputerTerminalError.refused(.gone)
        case .refused(_, "locked"): ComputerTerminalError.refused(.needsOpen)
        case .refused(_, "too_many"): ComputerTerminalError.refused(.tooMany)
        case .refused(_, "busy"): ComputerTerminalError.refused(.busy)
        case .refused(_, "other_shell"): ComputerTerminalError.refused(.otherShell)
        case .refused: ComputerTerminalError.refused(.other)
        case .unreachable, .offline, .removed, .noConsent, .updateNeeded, .keyChanged: ComputerTerminalError.notSent
        }
    }
}

extension ComputerTerminalEnd {
    fileprivate init(_ reason: String?) {
        self =
            switch reason {
            case "shell_ended": .shellExited
            case "ended_by_phone": .endedOnPhone
            case "ended_by_desk": .endedOnComputer
            case "idle": .noInput
            case "phone_removed": .phoneRemoved
            case "switched_off": .switchedOff
            case "app_quit": .appQuit
            default: .other
            }
    }
}
