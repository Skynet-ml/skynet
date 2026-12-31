/** A fake ACP agent with two stored sessions of one folder, on two list pages. It never runs anything. */
import { appendFileSync, existsSync, readFileSync } from "node:fs";
import { createInterface } from "node:readline";

type Json = Record<string, any>;
const folder = process.argv[2]!;
const stored = [
  { sessionId: "old-1", cwd: folder, title: "First old session", updatedAt: "2026-12-01T10:00:00.000Z" },
  { sessionId: "elsewhere", cwd: "/elsewhere", title: "Other folder", updatedAt: "2026-12-01T10:00:00.000Z" },
  { sessionId: "old-2", cwd: folder, title: "Second old session", updatedAt: "2026-12-02T10:00:00.000Z" },
];
/** T3 starts the agent again for each request, so a delete must outlive the process. */
const deletedFile = `${folder}.deleted`;
const isDeleted = ({ sessionId }: Json) => existsSync(deletedFile) && readFileSync(deletedFile, "utf8").split("\n").includes(sessionId);
const send = (message: Json) => process.stdout.write(`${JSON.stringify({ jsonrpc: "2.0", ...message })}\n`);
const say = (sessionId: string, sessionUpdate: string, text: string) =>
  send({ method: "session/update", params: { sessionId, update: { sessionUpdate, messageId: `${sessionId}-${sessionUpdate}`, content: { type: "text", text } } } });

function handle(method: string, params: Json): Json {
  switch (method) {
    case "initialize":
      return { protocolVersion: 1, agentInfo: { name: "fake-old", version: "1" }, authMethods: [],
        agentCapabilities: { loadSession: true, mcpCapabilities: { http: true, sse: false }, promptCapabilities: {}, sessionCapabilities: { list: {}, delete: {} } } };
    case "session/list":
      return params["cursor"] ? { sessions: stored.slice(2).filter((session) => !isDeleted(session)) } : { sessions: stored.slice(0, 2), nextCursor: "page-2" };
    case "session/delete":
      appendFileSync(deletedFile, `${params["sessionId"]}\n`);
      return {};
    case "session/new":
      return { sessionId: crypto.randomUUID() };
    case "session/load":
      if (!stored.some(({ sessionId }) => sessionId === params["sessionId"])) throw new Error(`Session not found: ${params["sessionId"]}`);
      say(params["sessionId"], "user_message_chunk", `question of ${params["sessionId"]}`);
      say(params["sessionId"], "agent_message_chunk", `answer of ${params["sessionId"]}`);
      return {};
    case "session/prompt":
      say(params["sessionId"], "agent_message_chunk", `continued ${params["sessionId"]}`);
      return { stopReason: "end_turn" };
    default:
      throw new Error(`Method not found: ${method}`);
  }
}

createInterface({ input: process.stdin }).on("line", (line) => {
  if (!line.trim()) return;
  const message = JSON.parse(line) as Json;
  if (message["id"] === undefined || message["method"] === undefined) return;
  try {
    send({ id: message["id"], result: handle(message["method"], message["params"] ?? {}) });
  } catch (error) {
    send({ id: message["id"], error: { code: -32601, message: (error as Error).message } });
  }
}).on("close", () => process.exit(0));
