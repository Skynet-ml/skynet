import assert from "node:assert/strict";
import { test } from "node:test";

import { MCP_APPS, mcpHandoff, mcpUrlFor } from "./mcp-apps.ts";

const LOCAL = "http://127.0.0.1:48100/cli-mcp";
const PUBLIC = "https://relay.example.com/cli-mcp";

void test("a cloud app never gets the address of this Mac", () => {
  for (const app of MCP_APPS.filter((entry) => entry.cloud)) {
    assert.equal(mcpUrlFor(app, { local: LOCAL, public: null }), null, app.id);
    assert.equal(mcpUrlFor(app, { local: LOCAL, public: PUBLIC }), PUBLIC, app.id);
  }
});

void test("an app on this Mac uses the local address, and the hosted one on the web", () => {
  for (const app of MCP_APPS.filter((entry) => !entry.cloud)) {
    assert.equal(mcpUrlFor(app, { local: LOCAL, public: PUBLIC }), LOCAL, app.id);
    assert.equal(mcpUrlFor(app, { local: null, public: PUBLIC }), PUBLIC, app.id);
  }
});

void test("every handoff carries the server address", () => {
  for (const app of MCP_APPS) {
    const text = JSON.stringify(mcpHandoff(app.id, "cli", PUBLIC));
    assert.ok(text.includes(PUBLIC) || text.includes(encodeURIComponent(PUBLIC)), app.id);
  }
});

void test("the two servers get different names, so one client can hold both", () => {
  assert.deepEqual(mcpHandoff("claude-code", "cli", LOCAL), {
    kind: "commands",
    commands: [
      `claude mcp add --transport http skynet-cli ${LOCAL}`,
      "claude mcp login skynet-cli",
    ],
  });
  assert.deepEqual(mcpHandoff("codex", "optimization", PUBLIC), {
    kind: "commands",
    commands: [`codex mcp add skynet --url ${PUBLIC}`, "codex mcp login skynet"],
  });
});
