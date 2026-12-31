import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { it } from "node:test";
import { fileURLToPath } from "node:url";

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../..");

/** Run one .tsx client test file in a jiti child and fail with its output. */
function runClientTest(file: string) {
  const result = spawnSync(path.join(frontend, "node_modules/.bin/jiti"), [file], {
    cwd: frontend,
    encoding: "utf8",
    env: {
      ...process.env,
      NODE_TEST_CONTEXT: undefined,
      JITI_JSX: "1",
      JITI_ALIAS: JSON.stringify({ "@/": `${path.join(frontend, "src")}/` }),
    },
  });
  assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`);
}

// node --test only loads .ts, so the .tsx connectors tests run in jiti children.
void it("ConnectorsTab client tests pass", () => {
  runClientTest("src/features/connectors/components/connectors-tab.client.test.tsx");
});

void it("McpConnectionsList client tests pass", () => {
  runClientTest("src/features/connectors/components/mcp-connections-list.client.test.tsx");
});

void it("LocalMcpServers client tests pass", () => {
  runClientTest("src/features/connectors/components/local-mcp-servers.client.test.tsx");
});

void it("ServerLogo client tests pass", () => {
  runClientTest("src/features/connectors/components/server-logo.client.test.tsx");
});

void it("ConnectorPage client tests pass", () => {
  runClientTest("src/features/connectors/components/connector-page.client.test.tsx");
});

void it("import dialogs client tests pass", () => {
  runClientTest("src/features/connectors/components/import-dialogs.client.test.tsx");
});

void it("SourceControlSection client tests pass", () => {
  runClientTest("src/features/connectors/components/source-control.client.test.tsx");
});

void it("SecretSourcesSection client tests pass", () => {
  runClientTest("src/features/connectors/components/secret-sources.client.test.tsx");
});

void it("HostLoginDialog client tests pass", () => {
  runClientTest("src/features/connectors/components/host-login.client.test.tsx");
});
