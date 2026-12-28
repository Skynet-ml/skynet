import Foundation

@testable import SkynetCore

/// What the server stores for the recorded streams of `contracts/chat-stream/fixtures`.
///
/// The server's own code made these answers of `GET /agent/conversations/{id}`: each stream went through
/// `_wrap_with_persistence` into a database, and `conversation_detail` read it. Only the times are fixed values.
enum StoredChats {
    static func json(_ name: String) -> ChatJSON {
        try! JSONDecoder().decode(ChatJSON.self, from: Data(texts[name]!.utf8))
    }

    /// The stored messages of a chat.
    static func rows(_ name: String) -> [ChatJSON] { json(name).object!["messages"]!.array! }

    static let names = texts.keys.sorted()

    private static let texts = [
        "approval": #"""
            {"id": "c-approval", "title": "Submit the run", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Submit the run", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "The run started.", "tool_calls": [{"id": "e1", "tool": "submit_job", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"budget": 12.0}, "result": {"id": "run-1"}}}, {"id": "e2", "tool": "delete_job", "reason": "", "status": "error", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"id": "run-0"}, "result": "User declined"}}, {"id": "e3", "tool": "delete_job", "reason": "", "status": "error", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"id": "run-2"}, "result": "User declined"}}], "model": "acme/large", "stats": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 80, "cost_partial": false, "reply_output_tokens": 80, "cents": 0.4, "duration_ms": 4200, "ttft_ms": 600, "final_answer_at": 1798365600000, "account": {"kind": "managed"}}, "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "cli": #"""
            {"id": "c-cli", "title": "Plan the fix", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Plan the fix", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "The plan is ready.", "tool_calls": [{"id": "k1", "tool": "Read", "reason": "add.py", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"file_path": "add.py"}, "kind": "file_read", "result": "2"}}], "model": "acme/large", "stats": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 80, "cost_partial": false, "reply_output_tokens": 80, "cents": 0.4, "duration_ms": 4200, "ttft_ms": 600, "final_answer_at": 1798365600000, "account": {"kind": "managed"}}, "plan": "1. Fix add.py", "commentary": "I read the code. Now I plan.", "narration": [{"text": "I read the code. ", "toolsBefore": 0}, {"text": "Now I plan.", "toolsBefore": 1}], "notices": [{"level": "warning", "kind": "retry", "message": "The provider is busy.", "retry_in_s": 5, "at": 1798365601000}, {"level": "info", "kind": "compaction", "message": "", "at": 1798365601000}, {"level": "warning", "kind": "account_limit", "message": "", "limit": {"provider": "claude-code", "account": {"id": "first"}, "others": [{"id": "work"}], "resets_at": 1798369200}, "at": 1798365601000}], "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "compaction": #"""
            {"id": "c-compaction", "title": "Go on", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Go on", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "I go on.", "model": "acme/large", "stats": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 80, "cost_partial": false, "reply_output_tokens": 80, "cents": 0.4, "duration_ms": 4200, "ttft_ms": 600, "final_answer_at": 1798365600000, "account": {"kind": "managed"}}, "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "cut": #"""
            {"id": "c-cut", "title": "Fix the test", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Fix the test", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "The answer is cut in the mid", "tool_calls": [{"id": "h1", "tool": "read_file", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"path": "add.py"}, "result": "2"}}], "thinking": [{"startedAt": 1798365601000, "toolsBefore": 0, "reasoning": "I read it.", "endedAt": 1798365602000, "summary": "I read it."}], "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "error": #"""
            {"id": "c-error", "title": "Fix the test", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Fix the test", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "I start.late text", "tool_calls": [{"id": "g1", "tool": "read_file", "reason": "", "status": "error", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"path": "add.py"}}}], "todos": {"explanation": "", "steps": [{"step": "Fix", "status": "in_progress"}], "cut_short": true}, "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "question": #"""
            {"id": "c-question", "title": "Plan the change", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Plan the change", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "I use Postgres.", "model": "acme/large", "stats": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 80, "cost_partial": false, "reply_output_tokens": 80, "cents": 0.4, "duration_ms": 4200, "ttft_ms": 600, "final_answer_at": 1798365600000, "account": {"kind": "managed"}}, "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "rejoin": #"""
            {"id": "c-rejoin", "title": "Count to four", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Count to four", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "two, three, four.", "tool_calls": [{"id": "i1", "tool": "read_file", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"path": "n.txt"}, "result": "4"}}], "model": "acme/large", "stats": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 80, "cost_partial": false, "reply_output_tokens": 80, "cents": 0.4, "duration_ms": 4200, "ttft_ms": 600, "final_answer_at": 1798365600000, "account": {"kind": "managed"}}, "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "steer": #"""
            {"id": "c-steer", "title": "Fix the test", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Fix the test", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "First part.", "tool_calls": [{"id": "l1", "tool": "read_file", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"path": "add.py"}, "result": "2"}}], "thinking": [{"startedAt": 1798365601000, "toolsBefore": 0, "reasoning": "I start.", "endedAt": 1798365602000, "summary": "I start."}], "id": 103, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "user", "content": "Also fix the docs", "steer": true, "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "Second part.", "model": "acme/large", "stats": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 80, "cost_partial": false, "reply_output_tokens": 80, "cents": 0.4, "duration_ms": 4200, "ttft_ms": 600, "final_answer_at": 1798365600000, "account": {"kind": "managed"}}, "thinking": [{"startedAt": 1798365601000, "toolsBefore": 0, "reasoning": "The docs too.", "endedAt": 1798365602000, "summary": "Plan the docs"}], "id": 104, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "stop": #"""
            {"id": "c-stop", "title": "Fix the test", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Fix the test", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "I found one ", "tool_calls": [{"id": "f1", "tool": "exec_command", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"cmd": "pytest -q"}, "kind": "command", "result": "1 failed"}}, {"id": "f2", "tool": "read_file", "reason": "", "status": "error", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"path": "add.py"}}}], "todos": {"explanation": "", "steps": [{"step": "Fix", "status": "in_progress"}], "cut_short": true}, "thinking": [{"startedAt": 1798365601000, "toolsBefore": 0, "reasoning": "I run the tests.", "endedAt": 1798365602000, "summary": "I run the tests."}], "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "subagents": #"""
            {"id": "c-subagents", "title": "Review this", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Review this", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "One review is done.", "tool_calls": [{"id": "s1", "tool": "subagent", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"task": "Review the diff", "model": "acme/small"}, "kind": "subagent", "stoppable": true, "uncollected": true, "not_started": true, "transcript": [{"kind": "thinking", "text": "Look at the diff.", "at": 1798365601000, "end": 1798365602000, "tools": 0}, {"kind": "text", "text": "The diff is fine.", "at": 1798365601000, "end": 1798365602000, "tools": 1}], "result": "The diff is fine."}}, {"id": "s1a", "tool": "read_file", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"path": "add.py"}, "parentId": "s1", "result": "2"}}, {"id": "s2", "tool": "subagent", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"task": "Run all tests"}, "kind": "subagent", "stoppable": true, "result": "", "background": true, "backgroundEnd": "completed", "backgroundEndedAt": 1798365602000, "transcript": [{"kind": "text", "text": "All tests pass.", "at": 1798365601000, "end": 1798365602000, "tools": 0}]}}, {"id": "s3", "tool": "subagent", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"task": "Never ends"}, "kind": "subagent", "stoppable": true, "result": "The user stopped it.", "stopped": true}}, {"id": "s4", "tool": "subagent", "reason": "", "status": "error", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"model": "acme/none"}, "kind": "subagent", "stoppable": false, "result": "no credit", "startFailure": "credit"}}, {"id": "s5", "tool": "exec_command", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"cmd": "npm run dev"}, "kind": "command", "result": "", "background": true, "stoppable": false, "backgroundEnd": "failed", "backgroundEndedAt": 1798365602000, "backgroundReason": "time_limit", "backgroundExitCode": 137, "backgroundOutput": "killed"}}], "model": "acme/large", "stats": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 80, "cost_partial": false, "reply_output_tokens": 80, "cents": 0.4, "duration_ms": 4200, "ttft_ms": 600, "final_answer_at": 1798365600000, "account": {"kind": "managed"}}, "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "text": #"""
            {"id": "c-text", "title": "What is a mutex?", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "What is a mutex?", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "A mutex is a lock.\n\nשלום one holder at a time.", "model": "acme/large", "stats": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 80, "cost_partial": false, "reply_output_tokens": 80, "cents": 0.7, "duration_ms": 4200, "ttft_ms": 600, "final_answer_at": 1798365600000, "account": {"kind": "managed"}}, "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "thinking": #"""
            {"id": "c-thinking", "title": "Fix the test", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Fix the test", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "The test is wrong.", "tool_calls": [{"id": "a1", "tool": "read_file", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"path": "tests/test_a.py"}, "result": "assert add(1, 1) == 3"}}], "model": "acme/large", "stats": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 80, "cost_partial": false, "reply_output_tokens": 80, "cents": 0.4, "duration_ms": 4200, "ttft_ms": 600, "final_answer_at": 1798365600000, "account": {"kind": "managed"}}, "thinking": [{"startedAt": 1798365601000, "toolsBefore": 0, "reasoning": "I read the test first.", "endedAt": 1798365602000, "summary": "Read the test"}, {"startedAt": 1798365601000, "toolsBefore": 1, "reasoning": "The expected value is wrong.", "endedAt": 1798365602000, "summary": "Found the wrong value"}], "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "todos": #"""
            {"id": "c-todos", "title": "Fix the test", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Fix the test", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "Done.", "tool_calls": [{"id": "d1", "tool": "write_todos", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"todos": [{"content": "Read", "status": "in_progress"}, {"content": "Fix", "status": "pending"}]}, "result": "ok"}}], "model": "acme/large", "stats": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 80, "cost_partial": false, "reply_output_tokens": 80, "cents": 0.4, "duration_ms": 4200, "ttft_ms": 600, "final_answer_at": 1798365600000, "account": {"kind": "managed"}}, "todos": {"explanation": "Two steps", "steps": [{"step": "Read", "status": "completed"}, {"step": "Fix", "status": "completed", "active_form": "Fixing"}]}, "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "tools": #"""
            {"id": "c-tools", "title": "Fix the test", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Fix the test", "start_steps": [{"id": "repository", "state": "done"}, {"id": "setup", "state": "done", "saved_copy": true}, {"id": "sandbox", "state": "done"}, {"id": "agent", "state": "done"}], "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "The test passes now.", "tool_calls": [{"id": "b1", "tool": "exec_command", "reason": "Run the tests", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"cmd": "pytest -q"}, "kind": "command", "result": "1 failed, 2 passed", "exitCode": 1}}, {"id": "b2", "tool": "create_artifact", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"title": "Report", "content": "# Report\nAll good."}, "result": {"artifact_id": "art-1", "version": 1}}}, {"id": "b3", "tool": "edit", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"path": "add.py"}, "kind": "file_change", "result": "ok", "changes": [{"path": "add.py", "change": "modify", "diff": "-1\n+2\n"}, {"path": "b/new.py", "change": "move", "diff": "", "oldPath": "a/old.py"}]}}, {"id": "b4", "tool": "view_image", "reason": "", "status": "error", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"path": "shot"}, "result": "no file", "media": [{"kind": "image", "problem": "unreadable"}]}}], "model": "acme/large", "stats": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 80, "cost_partial": false, "reply_output_tokens": 80, "cents": 0.4, "duration_ms": 4200, "ttft_ms": 600, "final_answer_at": 1798365600000, "account": {"kind": "managed"}}, "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
        "unknown": #"""
            {"id": "c-unknown", "title": "Hello", "pinned": false, "created_at": "2026-12-27T10:00:00.250000Z", "updated_at": "2026-12-27T10:00:00.250000Z", "tool_names": [], "owned": true, "messages": [
            {"role": "user", "content": "Hello", "id": 101, "created_at": "2026-12-27T10:00:00.250000Z"},
            {"role": "assistant", "content": "Hi there.", "tool_calls": [{"id": "j1", "tool": "read_file", "reason": "", "status": "done", "startedAt": 1798365601000, "endedAt": 1798365602000, "payload": {"arguments": {"path": "add.py"}, "result": "2"}}], "model": "acme/large", "stats": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 80, "cost_partial": false, "reply_output_tokens": 80, "cents": 0.4, "duration_ms": 4200, "ttft_ms": 600, "final_answer_at": 1798365600000, "account": {"kind": "managed"}}, "id": 102, "created_at": "2026-12-27T10:00:00.250000Z"}
            ]}
            """#,
    ]
}
