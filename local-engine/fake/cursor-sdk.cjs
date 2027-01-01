/**
 * Loaded into T3 with `NODE_OPTIONS=--require`: a stand-in for `@cursor/sdk`, whose licence keeps it out of this project.
 * It never leaves this computer.
 */
const Module = require("node:module");

class CursorSdkError extends Error {}
class AuthenticationError extends CursorSdkError {}
class ConfigurationError extends CursorSdkError {}
class InMemoryCredentialStore {
  async load() {
    return this.saved;
  }
  async save(credentials) {
    this.saved = credentials;
  }
  async clear() {
    this.saved = undefined;
  }
}

const agent = () => {
  const agentId = `agent-${process.pid}-${Date.now()}`;
  return {
    agentId,
    async send(message, { onDelta }) {
      const text = typeof message === "string" ? message : message.text;
      await onDelta({ update: { type: "text-delta", text: `Cursor heard: ${String(text).includes("knock") ? "knock" : "?"}` } });
      return { id: `run-${Date.now()}`, agentId, wait: async () => ({ id: "run", status: "finished" }), cancel: async () => {} };
    },
    close() {},
    async [Symbol.asyncDispose]() {},
  };
};
const none = async () => undefined;
const platform = {
  prewarmLocalWorkspace: async () => none,
  checkpointStore: { loadLatest: none },
  store: { runs: { get: none, list: async () => ({ items: [] }) } },
  getAgentMessages: async () => [],
  listRuns: async () => ({ items: [] }),
};
const sdk = {
  CursorSdkError, AuthenticationError, ConfigurationError, InMemoryCredentialStore,
  Cursor: {
    configure() {},
    auth: {
      async login({ store, onLoginUrl, signal }) {
        onLoginUrl("https://cursor.example.invalid/login");
        await new Promise((resolve, reject) => {
          setTimeout(resolve, 1500);
          signal.addEventListener("abort", () => reject(new Error("aborted")));
        });
        await store.save({ version: 1, apiKey: "made-up-browser-key", backendUrl: process.env.CURSOR_BACKEND_URL, createdAtMs: Date.now() });
      },
    },
  },
  Agent: { create: async () => agent(), resume: async () => agent(), listRuns: platform.listRuns, messages: { list: async () => [] } },
  createAgentPlatform: async () => platform,
};
const sqlite = { SqliteLocalAgentStore: { open: async () => ({ agents: {}, runs: {}, checkpoints: {}, runEvents: {}, dispose: none }) } };

const load = Module._load;
Module._load = function (name, ...rest) {
  if (name === "@cursor/sdk") return sdk;
  if (name === "@cursor/sdk/sqlite") return sqlite;
  return load.call(this, name, ...rest);
};
