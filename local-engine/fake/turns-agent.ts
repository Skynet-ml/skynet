/**
 * A fake ACP CLI for turns, approvals and models. It never runs a command and never edits a file.
 * The first argument is its name. The prompt text says what it does, in order:
 *   [[say:text]]    [[sleep:ms]]
 *   [[deaf:ms]]     as sleep, but a stop does not wake it
 *   [[blocks]]      lists the prompt blocks that it got
 *   [[state]]       lists its name, mode, model and effort
 *   [[tool:name]]   asks permission with once, always and no
 *   [[always:name]] asks permission with only always and no
 *   [[once:name]]   asks permission with only once and no
 *   [[ask]]         asks a form: one choice, several choices, free text, optional text
 * A request for a chat title gets "Title by <name>,<model>", or no JSON when the chat has [[no-title]].
 * Each answer that it gets comes back as text.
 */
import { createInterface } from "node:readline";

type Json = Record<string, any>;
interface Session { cancelled: boolean; wake: () => void; mode: string; model: string; effort: string }

const name = process.argv[2] ?? "agent";
const sessions = new Map<string, Session>();
const waiting = new Map<number, (message: Json) => void>();
let nextId = 1;

const send = (message: Json) => process.stdout.write(`${JSON.stringify({ jsonrpc: "2.0", ...message })}\n`);
const update = (sessionId: string, value: Json) => send({ method: "session/update", params: { sessionId, update: value } });
const say = (sessionId: string, text: string) => update(sessionId, { sessionUpdate: "agent_message_chunk", content: { type: "text", text: `${text}\n` } });
const request = (method: string, params: Json) =>
  new Promise<Json>((resolve) => {
    waiting.set(nextId, resolve);
    send({ id: nextId++, method, params });
  });

const configOptions = (session: Session) => [
  { id: "model", name: "Model", category: "model", type: "select", currentValue: session.model, options: [{ value: "small", name: "Small" }, { value: "large", name: "Large" }] },
  { id: "effort", name: "Effort", category: "thought_level", type: "select", currentValue: session.effort, options: [{ value: "low", name: "Low" }, { value: "high", name: "High" }] },
];
const modes = (session: Session) => ({ currentModeId: session.mode, availableModes: [{ id: "build", name: "Build" }, { id: "plan", name: "Plan" }] });

async function tool(sessionId: string, title: string, kind: "tool" | "once" | "always") {
  const toolCallId = crypto.randomUUID();
  const toolCall = { toolCallId, title, kind: "execute", status: "pending", rawInput: { command: title } };
  update(sessionId, { sessionUpdate: "tool_call", ...toolCall });
  const { result } = await request("session/request_permission", {
    sessionId,
    toolCall,
    options: [
      ...(kind === "always" ? [] : [{ optionId: "yes", name: "Allow", kind: "allow_once" }]),
      ...(kind !== "once" ? [{ optionId: "always", name: "Always allow", kind: "allow_always" }] : []),
      { optionId: "no", name: "Reject", kind: "reject_once" },
    ],
  });
  const answer = result?.outcome?.optionId ?? result?.outcome?.outcome ?? "error";
  update(sessionId, { sessionUpdate: "tool_call_update", toolCallId, status: answer === "yes" || answer === "always" ? "completed" : "failed" });
  say(sessionId, `${title}=${answer}`);
}

async function ask(sessionId: string) {
  const { result, error } = await request("elicitation/create", {
    sessionId,
    mode: "form",
    message: "Some questions",
    requestedSchema: {
      type: "object",
      properties: {
        color: { type: "string", title: "Which color?", enum: ["red", "blue"] },
        fruits: { type: "array", title: "Which fruits?", items: { type: "string", enum: ["apple", "pear", "plum"] } },
        reason: { type: "string", title: "Why?" },
        note: { type: "string", title: "A note?" },
      },
      required: ["color", "fruits", "reason"],
    },
  });
  say(sessionId, `form=${JSON.stringify(result ?? error)}`);
}

/** The first lines of T3's two title prompts. T3 adds its own instructions to normal messages, and they speak of titles and JSON too. */
const TITLE_PROMPT =
  /^(?:Generate a title that will help the user recognize this T3 Code thread weeks later\.|Regenerate the title for an existing T3 Code thread so the user can recognize it weeks later\.)$/m;

async function prompt(sessionId: string, session: Session, blocks: Json[]): Promise<string> {
  session.cancelled = false;
  const text = blocks.map((block) => block["text"] ?? "").join("\n");
  if (TITLE_PROMPT.test(text)) {
    say(sessionId, text.includes("[[no-title]]") ? "no" : JSON.stringify({ title: `Title by ${name},${session.model}` }));
    return "end_turn";
  }
  for (const [, step, value = ""] of text.matchAll(/\[\[(\w+)(?::([^\]]*))?\]\]/g)) {
    if (session.cancelled) break;
    if (step === "say") say(sessionId, value);
    else if (step === "blocks") say(sessionId, `blocks=${blocks.map((block) => (block["type"] === "image" ? `image(${block["mimeType"]},${block["data"]})` : block["type"])).join(",")} text=${text.replaceAll(/\[\[.*?\]\]/g, "")}`);
    else if (step === "state") say(sessionId, `state=${name},${session.mode},${session.model},${session.effort}`);
    else if (step === "tool" || step === "once" || step === "always") await tool(sessionId, value, step);
    else if (step === "ask") await ask(sessionId);
    else if (step === "deaf") await new Promise((resolve) => setTimeout(resolve, Number(value)));
    else if (step === "sleep") {
      await new Promise<void>((resolve) => {
        const timer = setTimeout(resolve, Number(value));
        session.wake = () => (clearTimeout(timer), resolve());
      });
    }
  }
  return session.cancelled ? "cancelled" : "end_turn";
}

async function handle(method: string, params: Json): Promise<Json> {
  const session = sessions.get(params["sessionId"]);
  switch (method) {
    case "initialize":
      return { protocolVersion: 1, agentInfo: { name, version: "1.0.0" }, agentCapabilities: { loadSession: true, promptCapabilities: { image: true } }, authMethods: [] };
    case "session/new":
    case "session/load": {
      const sessionId = params["sessionId"] ?? crypto.randomUUID();
      const fresh = session ?? { cancelled: false, wake: () => {}, mode: "build", model: "small", effort: "low" };
      sessions.set(sessionId, fresh);
      return { ...(method === "session/new" ? { sessionId } : {}), modes: modes(fresh), configOptions: configOptions(fresh) };
    }
    case "session/set_mode":
      session!.mode = params["modeId"];
      return {};
    case "session/set_config_option":
      if (params["configId"] === "model") session!.model = params["value"];
      else session!.effort = params["value"];
      return { configOptions: configOptions(session!) };
    case "session/prompt":
      return { stopReason: await prompt(params["sessionId"], session!, params["prompt"]) };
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
