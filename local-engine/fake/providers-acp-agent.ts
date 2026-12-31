/**
 * A fake ACP agent with a terminal sign-in. `$FAKE_ACP_STATE` is its sign-in file; `login` is its login command.
 * Every prompt reports 1200 of 8000 tokens. With `FAKE_ACP_NO_LOGIN` it has no sign-in method,
 * and with `FAKE_ACP_NO_LOGOUT` no sign-out. With `FAKE_ACP_BROWSER` its only sign-in asks to open an address.
 */
import { existsSync, rmSync, writeFileSync } from "node:fs";
import { createInterface } from "node:readline";

const state = process.env["FAKE_ACP_STATE"]!;
const lines = createInterface({ input: process.stdin });

if (process.argv.includes("login")) {
  process.stdout.write("Open https://example.invalid/login\r\nCode: ");
  lines.once("line", (code) => {
    if (code.trim() !== "good") {
      process.stdout.write("Wrong code\r\n");
      process.exit(3);
    }
    writeFileSync(state, "in");
    process.stdout.write("Signed in\r\n");
    process.exit(0);
  });
} else {
  const send = (message: object) => process.stdout.write(`${JSON.stringify({ jsonrpc: "2.0", ...message })}\n`);
  let asking: number | null = null;
  lines.on("line", (line) => {
    const { id, method, params, result: answer } = JSON.parse(line);
    if (id === "open-page" && asking !== null) {
      const accepted = answer?.action === "accept";
      if (accepted) writeFileSync(state, "in");
      send({ id: asking, ...(accepted ? { result: {} } : { error: { code: -32000, message: "Declined" } }) });
      asking = null;
    }
    if (id === undefined || method === undefined) return;
    const signedIn = existsSync(state) || process.env["FAKE_ACP_NO_LOGIN"] !== undefined;
    const result = (value: object) => send({ id, result: value });
    if (method === "initialize") {
      result({
        protocolVersion: 1,
        agentInfo: { name: "fake-login", version: "2.0.0" },
        agentCapabilities: { loadSession: true, mcpCapabilities: { http: true, sse: false }, promptCapabilities: {}, ...(process.env["FAKE_ACP_NO_LOGOUT"] ? {} : { auth: { logout: {} } }) },
        authMethods: process.env["FAKE_ACP_NO_LOGIN"] ? [] : process.env["FAKE_ACP_BROWSER"] ? [{ id: "browser", name: "Browser" }] : [{ id: "browser", name: "Browser" }, { id: "tty", name: "Terminal", type: "terminal", args: ["login"] }],
      });
    } else if (method === "authenticate") {
      asking = id;
      send({ id: "open-page", method: "elicitation/create", params: { mode: "url", requestId: id, elicitationId: "page-1", url: "https://example.invalid/login", message: "Sign in" } });
    } else if (method === "auth/logout") {
      rmSync(state, { force: true });
      result({});
    } else if ((method === "session/new" || method === "session/load") && !signedIn) {
      send({ id, error: { code: -32000, message: "Authentication required" } });
    } else if (method === "session/new") result({ sessionId: crypto.randomUUID() });
    else if (method === "session/load") result({});
    else if (method === "session/prompt") {
      const update = (value: object) => send({ method: "session/update", params: { sessionId: params.sessionId, update: value } });
      update({ sessionUpdate: "agent_message_chunk", content: { type: "text", text: "hello" } });
      update({ sessionUpdate: "usage_update", used: 1200, size: 8000 });
      result({ stopReason: "end_turn" });
    } else send({ id, error: { code: -32601, message: `no ${method}` } });
  });
}
