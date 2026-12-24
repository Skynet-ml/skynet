import assert from "node:assert/strict";
import { test } from "node:test";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { nameFromUrl, parseMcpConfig } from "./mcp-servers.ts";

void test("a pasted URL gives a free name from its host", () => {
  const none = new Set<string>();
  assert.equal(nameFromUrl("https://mcp.linear.app/mcp", none), "linear");
  assert.equal(nameFromUrl("https://example.com/mcp", none), "example");
  assert.equal(
    nameFromUrl("https://mcp.linear.app/mcp", new Set(["linear", "linear-2"])),
    "linear-3",
  );
  assert.equal(nameFromUrl("https://10.0.0.1/mcp", none), "");
  assert.equal(nameFromUrl("not a url", none), "");
});

void test("a configuration gives each server with no header or environment value", () => {
  const text = JSON.stringify({
    mcpServers: {
      "My Docs": { type: "http", url: "https://docs.example/mcp", headers: { "X-Key": "SECRET1" } },
      files: {
        command: "npx",
        args: ["-y", "@scope/files", "/tmp"],
        env: { FILES_KEY: "SECRET2" },
      },
      dev: { serverUrl: "http://localhost:3000/mcp" },
      broken: { args: [] },
    },
  });
  const servers = parseMcpConfig(text);
  assert.deepEqual(servers, [
    { name: "my-docs", label: "My Docs", kind: "url", url: "https://docs.example/mcp" },
    {
      name: "files",
      label: "files",
      kind: "command",
      command: "npx",
      args: ["-y", "@scope/files", "/tmp"],
      env: ["FILES_KEY"],
    },
    { name: "dev", label: "dev", kind: "url", url: "http://localhost:3000/mcp" },
    { name: "broken", label: "broken", kind: "unsupported" },
  ]);
  assert.ok(!JSON.stringify(servers).includes("SECRET"));
});

void test("the VS Code form and a bare map also work, and other text does not", () => {
  const entry = { url: "https://docs.example/mcp" };
  const expected = [{ name: "docs", label: "docs", kind: "url", url: entry.url }];
  assert.deepEqual(parseMcpConfig(JSON.stringify({ servers: { docs: entry } })), expected);
  assert.deepEqual(parseMcpConfig(JSON.stringify({ docs: entry })), expected);
  for (const text of ["", "{", "[]", "null", "{}", '{"a":1}', '{"mcpServers":[]}', '{"a":{"b":1}}'])
    assert.equal(parseMcpConfig(text), null, text);
});

void test("a server with a key in its address or command keeps only its name and the shown text", () => {
  const entries = [
    { command: "npx", args: ["server", "--api-key", "abc"] },
    { command: "npx", args: ["server", "--api-key=abc"] },
    { command: "npx", args: ["mcp-remote", "https://x.example", "--header", "X-Key: abc"] },
    { command: "docker", args: ["run", "-e", "TOKEN=abc", "image"] },
    { command: "sh", args: ["-c", "API_KEY=abc run"] },
    { command: "npx", args: ["pg", "postgres://user:abc@db.example/x"] },
    { command: "npx", args: ["server", "a1b2c3d4e5f6a7b8c9d0e1f2a3b4"] },
    // A token in three parts, each split off by a dot.
    { command: "npx", args: ["server", "a1b2c3d4e5f6.a1b2c3d4e5f6a7b8c9d0e1f2.a1b2c3"] },
    { command: "npx", args: ["server", "--api-key", "-abc"] },
    { command: "npx", args: ["server", "-p", "abc"] },
    { command: "npx", args: ["server", "--pat", "abc"] },
    { command: "npx", args: ["server", "X-Key: abc"] },
    { url: "https://x.example/abc/mcp" },
    { url: "https://x.example/mcp?key=abc" },
    { url: "https://x.example/s/a1b2c3d4e5f6a7b8c9d0e1f2a3b4/mcp" },
  ];
  for (const entry of entries) {
    const [server] = parseMcpConfig(JSON.stringify({ mcpServers: { it: entry } }))!;
    assert.equal(server!.kind, "secret", JSON.stringify(entry));
    assert.deepEqual(Object.keys(server!).sort(), ["kind", "label", "name", "shown"]);
    assert.match(JSON.stringify(server), /•••/);
    assert.doesNotMatch(JSON.stringify(server), /abc|a1b2/);
  }
});
