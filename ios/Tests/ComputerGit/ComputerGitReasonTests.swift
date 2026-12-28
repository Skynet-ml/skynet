import Foundation
import SkynetCore
import Testing

@testable import Skynet

/// The decision for each reason that the computer can send for a Git command. The text of a reason must be
/// true for each place in `backend/core/local/git_actions.py` that raises it.
struct ComputerGitReasonTests {
    /// The reasons of the contract, and the end of the key of their text.
    private static let texts = [
        "agent_works": "agent_works",
        "bad_branch_name": "bad_branch_name",
        "bad_message": "refused_text",
        "branch_exists": "branch_exists",
        "branch_in_use": "branch_in_use",
        "branch_not_found": "branch_not_found",
        "changed": "changed",
        "conflicts": "conflicts",
        "default_branch": "default_branch",
        "detached": "no_branch",
        "drafts_not_supported": "no_drafts",
        "file_refused": "file_refused",
        "fork_not_supported": "fork",
        "git_failed": "other",
        "git_missing": "no_git",
        "git_too_old": "no_git",
        "github_cli_missing": "no_github_tool",
        "hook_failed": "hook",
        "hook_timeout": "hook",
        "hooks_changed": "hooks_changed",
        "host_unreachable": "no_connection",
        "merge_in_progress": "unfinished",
        "no_identity": "no_identity",
        "no_remote": "no_remote",
        "no_remote_branch": "no_remote_branch",
        "not_fast_forward": "not_fast_forward",
        "not_on_github": "not_on_github",
        "not_pushed": "remote_differs",
        "not_repository": "no_repository",
        "not_repository_root": "no_repository",
        "not_signed_in": "no_sign_in",
        "nothing_to_commit": "nothing_to_commit",
        "private_file": "private_file",
        "pull_request_exists": "pull_request_exists",
        "pull_request_failed": "pull_request_not_confirmed",
        "push_refused": "push_refused",
        "rebase_in_progress": "unfinished",
        "rejected": "pull_first",
        "repository_busy": "busy",
        "same_branch": "same_branch",
        "signing_failed": "signing_failed",
        "timed_out": "answer_lost",
        "too_large": "too_large",
        "unborn_branch": "no_commit",
        "unsupported_remote": "unsupported_remote",
        "unsupported_repository": "no_repository",
    ]

    @Test func theTableHasEachReasonOfTheContract() throws {
        let file = URL(fileURLWithPath: #filePath)
            .appendingPathComponent("../../../../contracts/remote-control/protocol.schema.json").standardizedFileURL
        let schema = try JSONDecoder().decode(Schema.self, from: Data(contentsOf: file))
        let reasons = try #require(schema.reasons["git"])
        #expect(Set(reasons) == Set(Self.texts.keys))
    }

    @Test func eachReasonHasItsText() {
        for (reason, text) in Self.texts {
            let failure = RelayFailure.refused(code: "failed", reason: reason)
            #expect(key(failure) == "mobile.computer_git.problem.\(text)", "\(reason)")
        }
    }

    /// The bridge sends these for each command, so the Git list of the contract does not have them.
    @Test func eachOtherRefusalHasItsText() {
        let refusals: [(code: String, reason: String, text: String)] = [
            ("not_allowed", "", "not_allowed"), ("not_allowed", "busy", "computer_busy"),
            ("failed", "error", "answer_lost"), ("failed", "cancelled", "answer_lost"),
            ("failed", "bad_answer", "answer_lost"), ("failed", "", "other"), ("failed", "a_new_reason", "other"),
        ]
        for refusal in refusals {
            let failure = RelayFailure.refused(code: refusal.code, reason: refusal.reason)
            #expect(key(failure) == "mobile.computer_git.problem.\(refusal.text)", "\(refusal)")
        }
    }

    private func key(_ failure: RelayFailure) -> String {
        ComputerGitProblem(ComputerGitError(failure)).textKey
    }

    private struct Schema: Decodable {
        let reasons: [String: [String]]
    }
}
