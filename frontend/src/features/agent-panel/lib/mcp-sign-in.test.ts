import assert from "node:assert/strict";
import { test } from "node:test";

import { mcpSignInCommand } from "./mcp-sign-in.ts";

void test("a server that needs a sign-in gives its command", () => {
  assert.equal(
    mcpSignInCommand(
      "MCP server docs failed to start: The docs MCP server is not logged in. Run `codex mcp login docs`.",
    ),
    "codex mcp login docs",
  );
});

void test("another failure, or a name that the shell could read as more, gives none", () => {
  for (const message of [
    "MCP server docs failed to start: timed out",
    "Run `codex mcp login docs; rm x`",
    "Run `codex mcp login $(x)`",
    "Run `codex mcp login --help`",
    "Run codex mcp login docs",
  ])
    assert.equal(mcpSignInCommand(message), null, message);
});
