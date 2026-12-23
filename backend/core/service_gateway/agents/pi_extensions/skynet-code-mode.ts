/**
 * Pi extension that gives the model `run_code`: a script that calls the turn's tools (code mode).
 *
 * The script runs in a QuickJS WebAssembly machine in a worker thread of this process. It has no
 * files, network, environment, timers or modules. Each tool call goes to the backend's POST /code,
 * which checks, orders and runs it like a direct call (code_mode.py). The backend also keeps the
 * clock and the limits. When anything here fails to load, the turn keeps its normal tools.
 */
import { existsSync, realpathSync } from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

type ToolSpec = { name: string; description?: string; parameters?: Record<string, unknown> };
type Reply = { ok: boolean; error?: string; [key: string]: any };

const MEMORY_BYTES = 64 * 1024 * 1024;
// Only a backstop: the backend stops a script much earlier, and it does not count approval waits.
const BACKSTOP_MS = 24 * 60 * 60 * 1000;
const SEARCH = "search_tools";

/** Loads Pi's own code-mode package, which Pi does not offer to extensions as an import. */
async function loadMachine() {
  const folders = createRequire(realpathSync(process.argv[1])).resolve.paths("x") ?? [];
  const entry = folders.map((folder) => join(folder, "@earendil-works/pi-codemode/dist/index.js")).find(existsSync);
  if (!entry) throw new Error("pi-codemode is not installed");
  return await import(pathToFileURL(entry).href);
}

export default async function (pi: ExtensionAPI) {
  const base = process.env.SKYNET_BRIDGE_URL;
  const headers = { authorization: `Bearer ${process.env.SKYNET_BRIDGE_TOKEN}`, "content-type": "application/json" };
  const step = async (name: string, body: Record<string, unknown> = {}): Promise<Reply> => {
    const response = await fetch(`${base}/code`, {
      method: "POST",
      headers,
      body: JSON.stringify({ step: name, ...body }),
    });
    // The bridge sends whitespace while a step waits; JSON.parse skips it.
    return JSON.parse(await response.text()) as Reply;
  };

  try {
    const { CodemodeSandbox, renderDeclarations, toCodemodeIdentifier, comparableName } = await loadMachine();
    const taken = new Set([comparableName(SEARCH)]);
    const tools: { spec: ToolSpec; js: string; schema: Record<string, unknown> }[] = [];
    const declared: { name: string; js: string; text: string }[] = [];
    for (const spec of ((await step("tools")).tools ?? []) as ToolSpec[]) {
      const key = comparableName(spec.name);
      // Two names that the machine cannot tell apart: the second one stays a direct tool.
      if (taken.has(key)) continue;
      const schema = spec.parameters ?? { type: "object", properties: {} };
      try {
        const text: string = renderDeclarations({
          tools: [{ name: spec.name, description: spec.description ?? "", inputSchema: schema }],
        });
        declared.push({
          name: spec.name,
          js: toCodemodeIdentifier(spec.name),
          text: text.trim().split("\n").slice(1, -1).join("\n"),
        });
      } catch {
        continue;
      }
      taken.add(key);
      tools.push({ spec, js: toCodemodeIdentifier(spec.name), schema });
    }

    /** Runs one script and returns what the machine reports. */
    const execute = async (run: string, code: string, saved: Record<string, unknown>) => {
      let seq = 0;
      const ask = async (name: string, body: Record<string, unknown>) => {
        const reply = await step(name, body);
        if (!reply.ok) throw new Error(reply.error ?? "The call failed");
        return reply.value;
      };
      const machine = new CodemodeSandbox({
        timeoutMs: BACKSTOP_MS,
        memoryLimitBytes: MEMORY_BYTES,
        tools: [
          ...tools.map(({ spec, schema }) => ({
            name: spec.name,
            description: "",
            inputSchema: schema,
            execute: (args: unknown) => ask("call", { run, seq: seq++, name: spec.name, args: args ?? {} }),
          })),
          {
            name: SEARCH,
            description: "",
            inputSchema: { type: "object", properties: { query: { type: "string" } } },
            execute: (args: any) => ask("search", { query: args?.query ?? "" }),
          },
        ],
      });
      const stop = new AbortController();
      // The backend answers when the script must stop, or after it ended.
      void step("watch", { run }).then(
        (reply) => (reply.reason || !reply.ok) && stop.abort(),
        () => stop.abort(),
      );
      try {
        return await machine.execute(code, { signal: stop.signal, store: saved });
      } finally {
        await machine.close?.();
      }
    };

    // A trial run: a machine that cannot start here must not take the normal tools away.
    const trial = new CodemodeSandbox({ timeoutMs: 10_000, memoryLimitBytes: MEMORY_BYTES, tools: [] });
    const works = await trial.execute("return 1", {});
    await trial.close?.();
    if (!works.ok) throw new Error(works.error?.message);

    const ready = await step("ready", { tools: declared });
    if (!ready.ok) throw new Error(ready.error);
    const saved: Record<string, unknown> = {};
    pi.registerTool({
      name: ready.spec.name,
      label: ready.spec.name,
      description: ready.spec.description,
      parameters: Type.Unsafe(ready.spec.parameters),
      executionMode: "sequential",
      async execute(toolCallId, params: any) {
        const run = `code-${toolCallId}`;
        const code = String(params?.code ?? "");
        await step("start", { run, title: params?.title ?? "", code });
        let outcome: Record<string, unknown>;
        try {
          const result = await execute(run, code, saved);
          Object.assign(saved, result.storeWrites?.set);
          for (const key of result.storeWrites?.delete ?? []) delete saved[key];
          outcome = {
            ok: result.ok,
            value: result.value,
            error: result.error?.message,
            output: result.output.map((part: any) => (part.type === "text" ? part.text : "[image left out]")),
          };
        } catch (error) {
          outcome = { ok: false, error: String(error) };
        }
        const reply = await step("end", { run, ...outcome });
        if (!reply.ok) throw new Error(reply.error);
        return { content: [{ type: "text" as const, text: String(reply.text) }], details: undefined };
      },
    });
  } catch (error) {
    console.error(`Code mode is not available: ${error}`);
  }
}
