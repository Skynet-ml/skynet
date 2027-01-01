/**
 * A fake coding CLI that speaks ACP v1 over stdio. It never runs a command and never edits a file.
 * The prompt text says what it does, in order:
 *   [[say:text]]   streams text in small pieces    [[think:text]]  streams reasoning
 *   [[tool:name]]  asks permission, then runs a pretend command
 *   [[mcp:name]]   asks permission, then calls that tool on the chat's own `skynet-*` MCP server
 *   [[t3:tool b64]] asks permission, then calls T3's own server; `b64` is the JSON input in base64
 *   [[stream:text]] runs a pretend command that prints one line at a time (lines split by `|`)
 *   [[steps:n]]    runs n pretend commands with no permission
 *   [[usage:n/size]] reports the context use
 *   [[servers]]    lists the names of the MCP servers this session got
 *   A turn that T3 continues after a restart calls `whoami` on that server.
 *   [[sleep:ms]]   waits (a cancel ends it)
 *   [[ask]]        asks the user one question and waits for the answer
 * With no directive it repeats the prompt.
 */
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";

interface McpServer { type?: string; name: string; url?: string; headers?: { name: string; value: string }[]; command?: string; args?: string[]; env?: { name: string; value: string }[] }
interface Session { servers: McpServer[]; cancelled: boolean; wake: () => void }
type Json = Record<string, any>;

const sessions = new Map<string, Session>();
const waiting = new Map<number, (message: Json) => void>();
let nextId = 1;

const send = (message: Json) => process.stdout.write(`${JSON.stringify({ jsonrpc: "2.0", ...message })}\n`);
const update = (sessionId: string, value: Json) => send({ method: "session/update", params: { sessionId, update: value } });
const request = (method: string, params: Json) =>
  new Promise<Json>((resolve) => {
    waiting.set(nextId, resolve);
    send({ id: nextId++, method, params });
  });

/** T3 gives its own server as a command that speaks MCP over stdio. */
function openStdio(server: McpServer) {
  const child = spawn(server.command!, server.args ?? [], {
    env: { ...process.env, ...Object.fromEntries((server.env ?? []).map(({ name, value }) => [name, value])) },
    stdio: ["pipe", "pipe", "ignore"],
  });
  const answers = new Map<number, (message: Json) => void>();
  createInterface({ input: child.stdout }).on("line", (line) => {
    if (!line.trim()) return;
    const message = JSON.parse(line) as Json;
    answers.get(message["id"])?.(message);
  });
  const post = (body: Json) => {
    child.stdin.write(`${JSON.stringify({ jsonrpc: "2.0", ...body })}\n`);
    return body["id"] === undefined ? Promise.resolve({}) : new Promise<Json>((resolve) => answers.set(body["id"], resolve));
  };
  return { post, close: () => child.kill() };
}

function openHttp(server: McpServer) {
  const headers: Record<string, string> = { "content-type": "application/json", accept: "application/json, text/event-stream" };
  for (const header of server.headers ?? []) headers[header.name] = header.value;
  const post = async (body: Json) => {
    const response = await fetch(server.url!, { method: "POST", headers, body: JSON.stringify({ jsonrpc: "2.0", ...body }) });
    if (!response.ok) throw new Error(`MCP HTTP ${response.status}`);
    const session = response.headers.get("mcp-session-id");
    if (session) headers["mcp-session-id"] = session;
    const text = await response.text();
    return text ? JSON.parse(text.startsWith("{") ? text : text.split("\n").find((line) => line.startsWith("data:"))!.slice(5)) : {};
  };
  return { post, close: () => {} };
}

async function callMcp(server: McpServer, tool: string, input: Json = {}): Promise<string> {
  const { post, close } = server.command ? openStdio(server) : openHttp(server);
  await post({ id: 1, method: "initialize", params: { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "fake", version: "1" } } });
  await post({ method: "notifications/initialized" });
  const answer = await post({ id: 2, method: "tools/call", params: { name: tool, arguments: input } });
  close();
  return answer.result?.content?.[0]?.text ?? JSON.stringify(answer.error ?? answer);
}

async function tool(sessionId: string, title: string, kind: string, rawInput: Json, run: (toolCallId: string) => Promise<string>): Promise<void> {
  const toolCallId = crypto.randomUUID();
  const toolCall = { toolCallId, title, kind, status: "pending", rawInput, ...(rawInput["server"] ? { _meta: { is_mcp_tool_call: true } } : {}) };
  update(sessionId, { sessionUpdate: "tool_call", ...toolCall });
  const { result } = await request("session/request_permission", {
    sessionId,
    toolCall,
    options: [
      { optionId: "yes", name: "Allow", kind: "allow_once" },
      { optionId: "always", name: "Always allow", kind: "allow_always" },
      { optionId: "no", name: "Reject", kind: "reject_once" },
    ],
  });
  const allowed = result?.outcome?.outcome === "selected" && result.outcome.optionId !== "no";
  let output = "not allowed";
  let status = "failed";
  if (allowed) {
    try {
      output = await run(toolCallId);
      status = "completed";
    } catch (error) {
      output = String(error);
    }
  }
  update(sessionId, { sessionUpdate: "tool_call_update", toolCallId, status, rawOutput: { output }, content: [{ type: "content", content: { type: "text", text: output } }] });
  say(sessionId, `${title}: ${output}\n`);
}

const say = (sessionId: string, text: string, kind = "agent_message_chunk") =>
  update(sessionId, { sessionUpdate: kind, content: { type: "text", text } });

async function prompt(sessionId: string, session: Session, text: string): Promise<string> {
  session.cancelled = false;
  const steps = [...text.matchAll(/\[\[(\w+)(?::([^\]]*))?\]\]/g)];
  // T3's own text for a turn that it continues has no steps.
  if (text.includes("Continue where you left off.") && session.servers.some(({ name }) => name.startsWith("skynet-"))) steps.push(["", "mcp", "whoami"] as unknown as RegExpExecArray);
  if (steps.length === 0) say(sessionId, `echo: ${text}`);
  for (const [, name, value = ""] of steps) {
    if (session.cancelled) break;
    if (name === "say" || name === "think") {
      for (const piece of value.match(/.{1,8}/gsu) ?? []) {
        say(sessionId, piece, name === "say" ? "agent_message_chunk" : "agent_thought_chunk");
        await new Promise((resolve) => setTimeout(resolve, 20));
      }
    } else if (name === "tool") {
      await tool(sessionId, value, "execute", { command: value }, async () => `ran ${value}`);
    } else if (name === "stream") {
      const lines = value.split("|");
      await tool(sessionId, value, "execute", { command: "stream" }, async (toolCallId) => {
        for (let count = 1; count <= lines.length; count++) {
          const text = lines.slice(0, count).join("\n");
          update(sessionId, { sessionUpdate: "tool_call_update", toolCallId, status: "in_progress", rawOutput: { output: text }, content: [{ type: "content", content: { type: "text", text } }] });
          await new Promise((resolve) => setTimeout(resolve, 300));
        }
        return lines.join("\n");
      });
    } else if (name === "steps") {
      for (let step = 1; step <= Number(value); step++) {
        const command = `step ${step}`;
        update(sessionId, { sessionUpdate: "tool_call", toolCallId: crypto.randomUUID(), title: command, kind: "execute", status: "completed", rawInput: { command } });
      }
    } else if (name === "usage") {
      const [used, size] = value.split("/").map(Number);
      update(sessionId, { sessionUpdate: "usage_update", used, size });
    } else if (name === "mcp" || name === "t3") {
      const [called = "", encoded] = value.split(" ");
      const input = encoded ? JSON.parse(Buffer.from(encoded, "base64").toString()) : {};
      const server = session.servers.find((candidate) => (name === "t3" ? candidate.name === "t3-code" : candidate.name.startsWith("skynet-")));
      const rawInput = { server: server?.name ?? "none", tool: called, arguments: input };
      await tool(sessionId, `mcp ${called}`, "other", rawInput, () => (server ? callMcp(server, called, input) : Promise.reject(new Error("no such server"))));
    } else if (name === "servers") {
      say(sessionId, `servers=${session.servers.map((server) => server.name).join(",")}\n`);
    } else if (name === "ask") {
      const requestedSchema = { type: "object", properties: { color: { type: "string", title: "Which color?", enum: ["red", "blue"] } }, required: ["color"] };
      const { result } = await request("elicitation/create", { sessionId, mode: "form", message: "A question", requestedSchema });
      say(sessionId, `color=${result?.content?.color}\n`);
    } else if (name === "sleep") {
      await new Promise<void>((resolve) => {
        const timer = setTimeout(resolve, Number(value));
        session.wake = () => (clearTimeout(timer), resolve());
      });
    }
  }
  return session.cancelled ? "cancelled" : "end_turn";
}

async function handle(method: string, params: Json): Promise<Json> {
  switch (method) {
    case "initialize":
      return {
        protocolVersion: 1,
        agentInfo: { name: "skynet-fake", version: "1.0.0" },
        agentCapabilities: { loadSession: true, mcpCapabilities: { http: true, sse: false }, promptCapabilities: {} },
        authMethods: [],
      };
    case "session/new":
    case "session/load": {
      const sessionId = params["sessionId"] ?? crypto.randomUUID();
      sessions.set(sessionId, { servers: params["mcpServers"] ?? [], cancelled: false, wake: () => {} });
      return method === "session/new" ? { sessionId } : {};
    }
    case "session/prompt": {
      const session = sessions.get(params["sessionId"]);
      if (!session) throw new Error("unknown session");
      const text = params["prompt"].map((block: Json) => block["text"] ?? "").join("\n");
      return { stopReason: await prompt(params["sessionId"], session, text) };
    }
    default:
      throw Object.assign(new Error(`Method not found: ${method}`), { code: -32601 });
  }
}

createInterface({ input: process.stdin }).on("line", (line) => {
  if (!line.trim()) return;
  const message = JSON.parse(line) as Json;
  if (message["method"] === undefined) {
    waiting.get(message["id"])?.(message);
    waiting.delete(message["id"]);
  } else if (message["id"] === undefined) {
    const session = message["method"] === "session/cancel" ? sessions.get(message["params"].sessionId) : undefined;
    if (session) {
      session.cancelled = true;
      session.wake();
    }
  } else {
    handle(message["method"], message["params"] ?? {}).then(
      (result) => send({ id: message["id"], result }),
      (error) => send({ id: message["id"], error: { code: error.code ?? -32603, message: String(error.message) } }),
    );
  }
}).on("close", () => process.exit(0));
