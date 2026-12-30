/**
 * A fake ACP CLI that edits files in its session folder, for the rewind and worktree tests.
 * Only the last line with a directive counts, because T3 repeats the kept chat in the prompt after a rewind:
 *   [[write:path=text]]  [[delete:path]]  [[sleep:ms]]  [[knows:word]] says if the prompt repeats that word
 */
import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { createInterface } from "node:readline";

type Json = Record<string, any>;
const folders = new Map<string, string>();
const send = (message: Json) => process.stdout.write(`${JSON.stringify({ jsonrpc: "2.0", ...message })}\n`);

async function prompt(sessionId: string, text: string): Promise<void> {
  const say = (reply: string) =>
    send({ method: "session/update", params: { sessionId, update: { sessionUpdate: "agent_message_chunk", content: { type: "text", text: reply } } } });
  const lines = text.split("\n");
  const last = lines.findLastIndex((line) => line.includes("[["));
  for (const [, name, value = ""] of (lines[last] ?? "").matchAll(/\[\[(\w+):([^\]]*)\]\]/g)) {
    if (name === "sleep") await new Promise((resolve) => setTimeout(resolve, Number(value)));
    else if (name === "knows") say(`${value}: ${lines.slice(0, last).join("\n").includes(value) ? "yes" : "no"}. `);
    else {
      const [path = "", content = ""] = value.split("=");
      const file = join(folders.get(sessionId)!, path);
      if (name === "delete") rmSync(file);
      else {
        mkdirSync(dirname(file), { recursive: true });
        writeFileSync(file, `${content}\n`);
      }
    }
  }
  say("done");
}

async function handle(method: string, params: Json): Promise<Json> {
  switch (method) {
    case "initialize":
      return { protocolVersion: 1, agentInfo: { name: "skynet-files", version: "1.0.0" }, agentCapabilities: { loadSession: true, promptCapabilities: {} }, authMethods: [] };
    case "session/new":
    case "session/load": {
      const sessionId = params["sessionId"] ?? crypto.randomUUID();
      folders.set(sessionId, params["cwd"]);
      return method === "session/new" ? { sessionId } : {};
    }
    case "session/prompt":
      await prompt(params["sessionId"], params["prompt"].map((block: Json) => block["text"] ?? "").join("\n"));
      return { stopReason: "end_turn" };
    default:
      throw Object.assign(new Error(`Method not found: ${method}`), { code: -32601 });
  }
}

createInterface({ input: process.stdin }).on("line", (line) => {
  if (!line.trim()) return;
  const message = JSON.parse(line) as Json;
  if (message["method"] === undefined || message["id"] === undefined) return;
  handle(message["method"], message["params"] ?? {}).then(
    (result) => send({ id: message["id"], result }),
    (error) => send({ id: message["id"], error: { code: error.code ?? -32603, message: String(error.message) } }),
  );
}).on("close", () => process.exit(0));
