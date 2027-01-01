import assert from "node:assert/strict";
import { test } from "node:test";

import { ownSnippet } from "./search-snippet.ts";

const LINE = "This chat started before this session. These are its newest messages, for context.";

test("a search preview has only the words of the chat", () => {
  for (const [query, snippet, own] of [
    ["report", 'fix the report <skynet_context id="0123456789ab"> the scr', "fix the report"],
    ["report", "the report screen </skynet_context>", null],
    ["report", "fix the report", "fix the report"],
    ["report", "…fix the report <skynet_con…", "…fix the report…"],
    ["fix report", "…ier_conversation> fix the report…", "…fix the report…"],
    ['"the report"', "…ier_conversation> fix the report…", "…fix the report…"],
    ["resume", "…ier_conversation> my Résumé…", "…my Résumé…"],
    ["for context", "for context. the build is red", "for context. the build is red"],
    ["for context", "…for context. the build is red", "…for context. the build is red"],
    ["newest messages", `<earlier_conversation> ${LINE} User: hi…`, null],
    ["hi", `<earlier_conversation> ${LINE} User: hi…`, "User: hi…"],
  ] as const)
    assert.equal(ownSnippet(snippet, query), own, `${query} in ${snippet}`);
});
