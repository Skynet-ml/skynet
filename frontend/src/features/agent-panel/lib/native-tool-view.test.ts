import assert from "node:assert/strict";
import { test } from "node:test";

import { mcpParts, nativeToolView, parseJsonText, parseTagText, resultText, todoItems, webHits } from "./native-tool-view.ts";
import { diffLineKinds, diffStat } from "./tool-row-stats.ts";

void test("a file read, edit and write open to their path and text", () => {
  assert.deepEqual(nativeToolView("Read", "file_read", { file_path: "src/a.ts" }, "1→x\n2→y"), {
    type: "read",
    path: "src/a.ts",
    excerpt: "1→x\n2→y",
  });
  assert.deepEqual(
    nativeToolView("Edit", "file_change", { file_path: "a.py", old_string: "old\nx", new_string: "new" }, ""),
    { type: "edit", path: "a.py", diff: "@@ -1,2 +1,1 @@\n-old\n-x\n+new" },
  );
  const multi = nativeToolView(
    "MultiEdit",
    "file_change",
    { file_path: "a.py", edits: [{ old_string: "a", new_string: "b" }, { old_string: "c", new_string: "d" }] },
    "",
  );
  assert.equal(multi?.type === "edit" && multi.diff, "@@ -1,1 +1,1 @@\n-a\n+b\n@@ -1,1 +1,1 @@\n-c\n+d");
  const indented = nativeToolView("Write", "file_change", { file_path: "a.md", content: "    code\nnext\n" }, "");
  assert.equal(indented?.type === "write" && indented.content, "    code\nnext\n");
  assert.deepEqual(nativeToolView("Write", "file_change", { file_path: "n.md", content: "# Hi" }, ""), {
    type: "write",
    path: "n.md",
    content: "# Hi",
  });
});

void test("an edit's lines that start like file headers still count as changed lines", () => {
  const view = nativeToolView(
    "Edit",
    "file_change",
    { file_path: "q.sql", old_string: "-- old note\n--- yaml", new_string: "++i;\n+++ x" },
    "",
  );
  assert.ok(view?.type === "edit");
  assert.deepEqual(diffLineKinds(view.diff), ["hunk", "remove", "remove", "add", "add"]);
  assert.deepEqual(diffStat([{ path: "q.sql", change: "modify", diff: view.diff }]), { additions: 2, deletions: 2 });
});

void test("a search opens to its query, its scope and its result lines", () => {
  assert.deepEqual(nativeToolView("Grep", "file_read", { pattern: "TODO", path: "src" }, "src/a.ts\n\nsrc/b.ts\n"), {
    type: "search",
    query: "TODO",
    scope: "src",
    results: ["src/a.ts", "src/b.ts"],
  });
  assert.deepEqual(nativeToolView("LS", "file_read", { path: "src" }, ""), {
    type: "search",
    query: "src",
    scope: "",
    results: [],
  });
});

void test("a web lookup opens to its target and the titles of its hits", () => {
  const body = 'Web search results for query: "x"\n\nLinks: [{"title":"Docs","url":"https://a.test/d"}]\n\nMore text';
  assert.deepEqual(nativeToolView("WebSearch", "web_search", { query: "x" }, body), {
    type: "web",
    target: "x",
    hits: [{ title: "Docs", url: "https://a.test/d" }],
    text: "More text",
  });
  const twoSearches =
    'Web search results for query: "y"\n\nLinks: [{"title":"A","url":"https://a.test"}]\n\nFirst part\n\n' +
    'Links: [{"title":"B","url":"https://b.test"},{"title":"A","url":"https://a.test"}]\n\nSecond part';
  assert.deepEqual(nativeToolView("WebSearch", "web_search", { query: "y" }, twoSearches), {
    type: "web",
    target: "y",
    hits: [
      { title: "A", url: "https://a.test" },
      { title: "B", url: "https://b.test" },
    ],
    text: "First part\n\nSecond part",
  });
  const reminded = `${body}\n\n\nREMINDER: You MUST include the sources above in your response.`;
  const search = nativeToolView("WebSearch", "web_search", { query: "x" }, reminded);
  assert.equal(search?.type === "web" && search.text, "More text", "the note to the model does not show");
  const page = "A page.\nREMINDER: You MUST include the sources above in your essay.";
  const essay = nativeToolView("WebFetch", "web_search", { url: "https://a.test" }, page);
  assert.equal(essay?.type === "web" && essay.text, page, "a page's own text stays");
  const answer = "The command is `pip install foo`. See the [docs](https://a.test/docs).";
  assert.deepEqual(nativeToolView("WebFetch", "web_search", { url: "https://a.test", prompt: "how?" }, answer), {
    type: "web",
    target: "https://a.test",
    hits: [{ title: "docs", url: "https://a.test/docs" }],
    text: answer,
  });
  assert.deepEqual(webHits("See [One](https://one.test) and [Two](http://two.test/p)."), [
    { title: "One", url: "https://one.test" },
    { title: "Two", url: "http://two.test/p" },
  ]);
  assert.deepEqual(webHits([{ title: "T", url: "https://t.test" }, { nope: 1 }]), [{ title: "T", url: "https://t.test" }]);
  const fetched = nativeToolView("WebFetch", "web_search", { url: "https://a.test", prompt: "sum" }, "Plain page text");
  assert.deepEqual(fetched, { type: "web", target: "https://a.test", hits: [], text: "Plain page text" });
});

void test("a to-do or plan tool opens to its checklist in each CLI's shape", () => {
  assert.deepEqual(
    todoItems({ todos: [{ content: "A", status: "completed", activeForm: "Doing A" }, { content: "B", status: "odd" }] }),
    [
      { text: "A", status: "completed" },
      { text: "B", status: "pending" },
    ],
  );
  assert.deepEqual(todoItems({ plan: [{ step: "S", status: "in_progress" }] }), [{ text: "S", status: "in_progress" }]);
  assert.deepEqual(todoItems({ todos: [{ description: "G", status: "pending" }, 3] }), [{ text: "G", status: "pending" }]);
  assert.equal(nativeToolView("TodoWrite", "other", { todos: [] }, ""), null);
  assert.deepEqual(
    todoItems({ todos: [{ content: "Kept", status: "pending" }, { content: "Dropped", status: "cancelled" }] }),
    [{ text: "Kept", status: "pending" }],
  );
});

void test("a subagent opens to its description and prompt; an MCP tool to its server and tool", () => {
  assert.deepEqual(
    nativeToolView("Task", "subagent", { description: "Find it", prompt: "Look", subagent_type: "Explore" }, ""),
    { type: "subagent", description: "Find it", prompt: "Look" },
  );
  assert.deepEqual(
    nativeToolView("agent", "subagent", {}, undefined),
    { type: "subagent", description: "", prompt: "" },
    "a host that names no task still gets the subagent's body",
  );
  assert.deepEqual(nativeToolView("mcp__github__create_issue", "mcp_tool", { title: "x" }, ""), {
    type: "mcp",
    server: "github",
    tool: "create_issue",
  });
  assert.deepEqual(mcpParts("search", "docs: search"), { server: "docs", tool: "search" });
  assert.deepEqual(mcpParts("search", "something else"), { server: "", tool: "search" });
});

void test("an unknown tool has no card, and JSON text and MCP content parts are read", () => {
  assert.equal(nativeToolView("frobnicate", "other", { a: 1 }, "ok"), null);
  assert.equal(nativeToolView("Read", "file_read", {}, "x"), null);
  assert.deepEqual(parseJsonText(' {"a": {"b": 1}} '), { a: { b: 1 } });
  assert.deepEqual(parseJsonText("[1, 2]"), [1, 2]);
  assert.equal(parseJsonText("{not json"), null);
  assert.equal(parseJsonText("plain"), null);
  assert.deepEqual(
    parseJsonText('{"id": 1234567890123456789, "ids": [-1234567890123456789]}'),
    { id: "1234567890123456789", ids: ["-1234567890123456789"] },
    "a bigint id keeps every digit",
  );
  const quoted = { id: "12345678901234567", text: 'say \\ "id": 12345678901234567, ok' };
  assert.deepEqual(parseJsonText(JSON.stringify(quoted)), quoted, "digits in a string stay as they are");
  assert.deepEqual(parseJsonText('{"id": 123456789012345, "n": 1.5}'), { id: 123456789012345, n: 1.5 });
  assert.equal(resultText([{ type: "text", text: "a" }, { type: "image" }, "b"]), "a\nb");
});

void test("a wait or result call lists its agents in each host's shape", () => {
  const reports = (tool: string, args: Record<string, unknown>, result: unknown) => {
    const view = nativeToolView(tool, "other", args, result);
    return view?.type === "agents" ? view.reports : view;
  };
  assert.deepEqual(
    reports("TaskOutput", { task_id: "a1" }, "<task_id>a1</task_id><task_type>local_agent</task_type><status>completed</status><output>It works.</output>"),
    [{ id: "a1", name: "", state: "done", text: "It works.", rest: "" }],
  );
  assert.deepEqual(reports("wait_agent", { ids: ["a", "b"] }, { status: { a: { completed: "Found it." }, b: "running" } }), [
    { id: "a", name: "", state: "done", text: "Found it.", rest: "" },
    { id: "b", name: "", state: "running", text: "", rest: "" },
  ]);
  assert.deepEqual(reports("mcp__skynet__wait_agent", { agent_id: "a" }, "The report."), [
    { id: "a", name: "", state: null, text: "The report.", rest: "" },
  ]);
  assert.equal(
    reports("TaskOutput", { task_id: "b1" }, "<task_id>b1</task_id><task_type>local_bash</task_type><output>ok</output>"),
    null,
    "a shell command's output is not an agent's",
  );
});

void test("a tool search lists the tools it found, and claims nothing when the host names none", () => {
  const results = (result: unknown) => {
    const view = nativeToolView("ToolSearch", "other", { query: "select:WebFetch" }, result);
    return view?.type === "search" ? view.results : view;
  };
  assert.deepEqual(results("WebFetch\nWebSearch"), ["WebFetch", "WebSearch"]);
  assert.equal(results(""), null);
});

void test("a wait keeps a JSON report and drops an agent's raw JSON log", () => {
  const report = (output: string) => {
    const result = `<task_id>a1</task_id><task_type>local_agent</task_type><status>completed</status><output>${output}</output>`;
    const view = nativeToolView("TaskOutput", "other", { task_id: "a1" }, result);
    return view?.type === "agents" ? view.reports[0]?.text : view;
  };
  assert.equal(report('{"score": 3}'), '{"score": 3}');
  assert.equal(report('{"type":"user"}\n{"type":"assistant"}'), "");
});

void test("a wait keeps every field of its result: in the agent it names, else in the note", () => {
  const agents = (result: unknown, ids = ["a"]) => {
    const view = nativeToolView("wait_agent", "other", { ids }, result);
    assert.ok(view?.type === "agents");
    const { reports, note } = view;
    return { reports: reports.map((r) => [r.id, r.state, r.text, r.rest]), note };
  };
  const only = (state: string | null, text = "", rest = "") => ({ reports: [["a", state, text, rest]], note: "" });
  const noted = (note: unknown) => ({ reports: [["a", null, "", ""]], note: JSON.stringify(note) });
  for (const empty of ["", {}, { content: [] }, "[]", { status: {}, timed_out: false }]) {
    assert.deepEqual(agents(empty), only(null));
  }
  assert.deepEqual(agents({ status: "running" }), only("running"));
  assert.deepEqual(agents({ completed: null }), only("done"));
  assert.deepEqual(agents({ failed: ["t1"] }), only(null, "", '{"failed":["t1"]}'));
  assert.deepEqual(agents({ score: 3 }), only(null, "", '{"score":3}'));
  assert.deepEqual(agents("<findings>Two bugs</findings>"), only(null, "", '{"findings":"Two bugs"}'));
  assert.deepEqual(agents({ status: "completed", summary: "Good", findings: [1] }), only("done", "Good", '{"findings":[1]}'));
  assert.deepEqual(agents({ id: "a", status: "completed", result: "Done." }), only("done", "Done."));
  assert.deepEqual(agents({ id: "a", status: "completed", note: "n1" }), only("done", "", '{"note":"n1"}'));
  // An answer with a name, an id or a list of its own is not about the asked agent.
  for (const answer of [
    { name: "Audit", status: "completed", result: "Done." },
    { id: "T1", status: "failed", note: "n1" },
    [{ id: "T1", status: "completed", note: "n1" }],
    { message: "Wait timed out.", timed_out: true },
    { status: {}, timed_out: true },
  ]) {
    assert.deepEqual(agents(answer), noted(answer));
  }
  assert.deepEqual(agents({ audit: "clean" }, ["a", "b"]).note, '{"audit":"clean"}');
  assert.deepEqual(agents({ status: { a: { completed: "ok" } }, timed_out: true }), {
    reports: [["a", "done", "ok", ""]],
    note: '{"status":{},"timed_out":true}',
  });
});

void test("parseTagText reads whole tag blocks only", () => {
  assert.deepEqual(parseTagText("<status>done</status>\n<output>a </b> <output>x</output></output>"), {
    status: "done",
    output: "a </b> <output>x</output>",
  });
  assert.equal(parseTagText("<p>Hi</p> there"), null);
  assert.equal(parseTagText("plain"), null);
});
