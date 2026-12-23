/**
 * Pi extension that gives the model `run_code`: a script that calls the turn's tools (code mode).
 *
 * The scripts run in one QuickJS WebAssembly machine in a worker thread (code-mode-machine.mjs). It
 * has no files, network or environment. Each tool call goes to the backend's POST /code, which
 * checks and runs it like a direct call (code_mode.py). The backend also keeps the script's wall
 * clock and the machine's state between turns. When anything here fails to load, the turn keeps its
 * normal tools, and the backend tells the user why.
 */
import { randomBytes } from "node:crypto";
import { existsSync, realpathSync } from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { Worker } from "node:worker_threads";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { watchScripts } from "./early-calls.mjs";

type ToolSpec = { name: string; description?: string; parameters?: Record<string, unknown> };
type Reply = { ok: boolean; error?: string; [key: string]: any };
/** Sends one step to the backend and returns its JSON text. */
type Send = (name: string, body?: Record<string, unknown>) => Promise<string>;
type Limits = { calls: number; open: number; error: string; compute_ms: number; compute_max_ms: number };
type Saved = { key: string; data: Uint8Array } | null;
type Report = {
  stopped?: "stopped" | "compute";
  value?: { text: string; json?: unknown };
  error?: string;
  consoleLines: number;
  unset: string[];
  rejections: string[];
  reset?: "stop" | "memory" | "crash";
};
type Script = { onMessage: (message: any) => void; done: (report: Report) => void };

const START_MS = 20_000;
// How long a stopped machine may take to report before its thread ends.
const STOP_MS = 3_000;
// The most bytes that leave a script: its logs, value and errors together, and the arguments of one call.
// The bridge refuses a body of more than 32 MiB (pi_bridge.py), which also carries the saved machine.
const SCRIPT_BYTES = 8 * 1024 * 1024;
// Kept free of logs, so that the value or the error always arrives.
const END_BYTES = 1024 * 1024;
const CUT = "\n[The rest was not kept: the text is too long.]";
const REJECTIONS = 10;
const REJECTION_CHARS = 2_000;
const STOPPED = "The script stopped before this call.";
const bytes = (value: unknown) => Buffer.byteLength(JSON.stringify(value) ?? "");
const refusal = (error: string) => JSON.stringify({ ok: false, throws: true, error });

/** Cuts a text until its JSON has at most this many bytes. */
function fit(text: string, room: number): string {
  let kept = text;
  for (let size = bytes(kept); size > room; size = bytes(kept + CUT))
    kept = kept.slice(0, Math.floor((kept.length * (room - CUT.length - 2)) / size));
  return kept === text ? text : kept + CUT;
}

/** Limits what the end of a script adds to its logs. */
function fitReport(report: Report, room: number): Report {
  const { value, error, rejections } = report;
  return {
    ...report,
    // The data repeats the text for the chat row, so it leaves first.
    value: value && (bytes(value) <= room ? value : { text: fit(value.text, room) }),
    error: error === undefined ? undefined : fit(String(error), room),
    rejections: rejections.slice(0, REJECTIONS).map((text) => text.slice(0, REJECTION_CHARS)),
  };
}

/** Finds a file of Pi's own dependencies, which Pi does not offer to extensions as imports. */
function find(path: string): string {
  const folders = createRequire(realpathSync(process.argv[1])).resolve.paths("x") ?? [];
  const found = folders.map((folder) => join(folder, path)).find(existsSync);
  if (!found) throw new Error(`${path} is not installed`);
  return found;
}

/** The worker thread with the machine. A thread that dies or hangs gives way to one with the last saved state. */
class Machine {
  private worker?: Worker;
  private closed = false;
  private end?: () => void;
  private stopFlag = new Int32Array(new SharedArrayBuffer(4));
  private script?: Script & { run: string };

  constructor(
    private readonly sizes: { memoryBytes: number; stateBytes: number },
    private readonly tools: { name: string; js: string }[],
    /** The machine's memory after the last script, or null when there is none to keep. */
    public saved: Saved,
  ) {}

  /** Gives a machine that starts from the same state. What it does never comes back here. */
  copy(): Machine {
    return new Machine(this.sizes, this.tools, this.saved);
  }

  /** Ends the thread at once, for a machine whose state nobody needs. */
  close() {
    this.closed = true;
    this.end?.();
  }

  /** Starts the thread. Returns whether the variables of earlier scripts came back. */
  async open(): Promise<boolean> {
    if (this.closed) throw new Error("The machine is closed");
    const worker = new Worker(new URL("./code-mode-machine.mjs", import.meta.url), {
      env: {},
      workerData: {
        ...this.sizes,
        quickjs: pathToFileURL(find("quickjs-wasi/dist/index.js")).href,
        wasmPath: find("quickjs-wasi/quickjs.wasm"),
        jiti: pathToFileURL(find("jiti/lib/jiti.mjs")).href,
        stopFlag: this.stopFlag,
      },
    });
    worker.unref();
    this.end = () => void worker.terminate();
    Atomics.store(this.stopFlag, 0, 0);
    let key = "";
    return await new Promise<boolean>((resolve, reject) => {
      const fail = (error: Error) => {
        clearTimeout(timer);
        if (this.worker === worker) this.lose();
        void worker.terminate();
        reject(error);
      };
      const timer = setTimeout(() => fail(new Error("The machine did not start")), START_MS);
      worker.on("error", fail);
      worker.on("exit", () => fail(new Error("The machine ended")));
      worker.on("message", (message: any) => {
        if (message.type === "ready") {
          clearTimeout(timer);
          this.worker = worker;
          key = message.key;
          worker.postMessage({ type: "tools", list: this.tools });
          resolve(message.restored);
        } else if (message.run !== this.script?.run) {
          return;
        } else if (message.type === "done") {
          // A script that did not start leaves the state as it was.
          if (message.state !== undefined) this.saved = message.state && { key, data: message.state };
          this.finish(message.report);
        } else {
          this.script?.onMessage(message);
        }
      });
      worker.postMessage({ type: "load", state: this.saved?.data, stateKey: this.saved?.key });
    });
  }

  /** Ends the present script with a report. */
  private finish(report: Report) {
    const script = this.script;
    this.script = undefined;
    script?.done(report);
  }

  /** Forgets a thread that ended by itself. */
  private lose() {
    this.worker = undefined;
    this.finish({
      consoleLines: 0,
      unset: [],
      rejections: [],
      error: "The machine that runs scripts ended.",
      reset: "crash",
    });
  }

  /** Runs one script to its end. */
  async run(run: string, code: string, computeMs: number, onMessage: Script["onMessage"]): Promise<Report> {
    if (!this.worker) await this.open();
    return await new Promise<Report>((done) => {
      this.script = { run, onMessage, done };
      this.worker!.postMessage({ type: "run", run, code, computeMs });
    });
  }

  /** Answers one request of a script with JSON text. */
  settle(run: string, id: number, reply: string) {
    this.worker?.postMessage({ type: "settle", run, id, reply });
  }

  /** Stops a script. A machine that does not report soon loses its thread. */
  stop(run: string) {
    if (this.script?.run !== run) return;
    Atomics.store(this.stopFlag, 0, 1);
    this.worker?.postMessage({ type: "stop", run });
    setTimeout(() => {
      if (this.script?.run !== run) return;
      const worker = this.worker;
      this.worker = undefined;
      this.finish({ stopped: "stopped", consoleLines: 0, unset: [], rejections: [], reset: "stop" });
      void worker?.terminate();
    }, STOP_MS).unref();
  }
}

/** One script: it sends the calls to the backend and collects what the script prints. */
async function runScript(machine: Machine, send: Send, limits: Limits, run: string, code: string, timeout: unknown) {
  const waiting: { id: number; name: string; start: () => void }[] = [];
  const unsent: string[] = [];
  const output: unknown[] = [];
  let printed = 0;
  let hidden = 0;
  let used = 0;
  let seq = 0;
  let open = 0;
  let ended = false;
  const sendNext = () => {
    while (open < limits.open && waiting.length > 0) {
      open++;
      waiting.shift()!.start();
    }
  };
  // Each request holds a connection of the backend process, which all users share. So a call past
  // the limit is refused here, and the others wait here in the order the script made them.
  const drop = () => {
    ended = true;
    for (const { id, name } of waiting.splice(0)) {
      unsent.push(name);
      machine.settle(run, id, refusal(STOPPED));
    }
  };
  const call = ({ id, kind, name, args }: { id: number; kind: string; name: string; args: string }) => {
    if (ended || used >= limits.calls) return machine.settle(run, id, refusal(ended ? STOPPED : limits.error));
    if (Buffer.byteLength(args) > SCRIPT_BYTES)
      return machine.settle(run, id, refusal(`${name}: the arguments are too large. The limit is 8 MiB.`));
    used++;
    const body = kind === "call" ? { seq: seq++, name, args: JSON.parse(args) } : JSON.parse(args);
    const start = () =>
      void send(kind, { run, ...body })
        .catch((error) => refusal(`${name}: ${error}`))
        .then((reply) => {
          open--;
          machine.settle(run, id, reply);
          sendNext();
        });
    waiting.push({ id, name, start });
    sendNext();
  };
  // The backend answers when the script must stop, or after it ended.
  const stop = () => {
    drop();
    machine.stop(run);
  };
  void send("watch", { run })
    .then(JSON.parse)
    .then((reply: Reply) => (reply.reason || !reply.ok) && stop(), stop);
  const computeMs = Math.min(Math.max(Number(timeout) || limits.compute_ms, 1), limits.compute_max_ms);
  const report = await machine.run(run, code, computeMs, (message) => {
    if (message.type === "call") call(message);
    else if (message.type === "returned") drop();
    else {
      const size = Buffer.byteLength(message.part);
      if (printed + size > SCRIPT_BYTES - END_BYTES) return void hidden++;
      printed += size;
      output.push(JSON.parse(message.part));
    }
  });
  drop();
  return { report: fitReport(report, SCRIPT_BYTES - printed), output, hidden, unsent };
}

export default async function (pi: ExtensionAPI) {
  const base = process.env.SKYNET_BRIDGE_URL;
  const headers = { authorization: `Bearer ${process.env.SKYNET_BRIDGE_TOKEN}`, "content-type": "application/json" };
  const send: Send = async (name, body = {}) => {
    const response = await fetch(`${base}/code`, {
      method: "POST",
      headers,
      body: JSON.stringify({ step: name, ...body }),
    });
    const text = await response.text();
    // The machine parses the reply itself, so a broken one must fail here.
    JSON.parse(text);
    return text;
  };
  // The bridge sends whitespace while a step waits; JSON.parse skips it.
  const step = async (name: string, body?: Record<string, unknown>) => JSON.parse(await send(name, body)) as Reply;

  try {
    const { renderDeclarations, schemaToType, toCodemodeIdentifier, comparableName } = await import(
      pathToFileURL(find("@earendil-works/pi-codemode/dist/index.js")).href
    );
    const offer = await step("tools");
    const taken = new Set<string>();
    const declared: { name: string; js: string; text: string; input: string }[] = [];
    for (const spec of (offer.tools ?? []) as ToolSpec[]) {
      const key = comparableName(spec.name);
      // Two names that a script cannot tell apart: the second one stays a direct tool.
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
          input: schemaToType(schema),
        });
      } catch {
        continue;
      }
      taken.add(key);
    }

    const { memory_bytes: memoryBytes, state_bytes: stateBytes, state } = offer.machine;
    const saved = state && { key: state.key, data: Buffer.from(state.data, "base64") };
    const machine = new Machine(
      { memoryBytes, stateBytes },
      declared.map(({ name, js }) => ({ name, js })),
      saved,
    );
    // Started before the switch: a machine that cannot start here must not take the normal tools away.
    const restored = await machine.open();
    const ready = await step("ready", { tools: declared, restored });
    if (!ready.ok) throw new Error(ready.error);
    pi.registerTool({
      name: ready.spec.name,
      label: ready.spec.name,
      description: ready.spec.description,
      parameters: Type.Unsafe(ready.spec.parameters),
      executionMode: "sequential",
      async execute(_toolCallId, params: any) {
        // Not the provider's call id: some providers repeat it, and two rows with one id become one.
        // The user answers with this id, which the API limits to 24 characters.
        const run = `code-${randomBytes(8).toString("hex")}`;
        const code = String(params?.code ?? "");
        const start = await step("start", { run, description: params?.description ?? "", code });
        if (!start.ok) throw new Error(start.error);
        let end: Record<string, unknown>;
        try {
          end = await runScript(machine, send, ready.limits, run, code, params?.timeout);
        } catch (error) {
          end = { report: { error: `The script did not run: ${error}` } };
        }
        const { saved } = machine;
        const state = saved && { key: saved.key, data: Buffer.from(saved.data).toString("base64") };
        const reply = await step("end", { run, state, ...end });
        if (!reply.ok) throw new Error(reply.error);
        const images = (reply.images ?? []).map((image: object) => ({ type: "image" as const, ...image }));
        return { content: [{ type: "text" as const, text: String(reply.text) }, ...images], details: undefined };
      },
    });

    if (ready.early) {
      const byName = new Map(declared.map(({ name, js }) => [name, js]));
      watchScripts(pi, {
        tool: ready.spec.name,
        early: new Map(ready.early.filter((name: string) => byName.has(name)).map((name: string) => [byName.get(name), name])),
        others: declared.filter(({ name }) => !ready.early.includes(name)).map(({ js }) => js),
        guess: (body: Record<string, unknown>) => step("guess", body),
        /** Runs a program beside the real scripts, in a machine that starts from their state and then goes away. */
        trial: async (
          code: string,
          call: (name: string, args: unknown) => Promise<unknown>,
          { signal, timeoutMs }: { signal: AbortSignal; timeoutMs: number },
        ) => {
          const copy = machine.copy();
          const close = () => copy.close();
          signal.addEventListener("abort", close, { once: true });
          const timer = setTimeout(close, timeoutMs);
          try {
            await copy.open();
            if (signal.aborted) return;
            await copy.run("early", code, timeoutMs, (message) => {
              // Every other request leaves the machine, so it gets no answer.
              if (message.type !== "call" || message.kind !== "call") return;
              void call(message.name, JSON.parse(message.args)).then((value) =>
                copy.settle("early", message.id, JSON.stringify({ ok: true, value })),
              );
            });
          } finally {
            clearTimeout(timer);
            signal.removeEventListener("abort", close);
            close();
          }
        },
      });
    }
  } catch (error) {
    console.error(`Code mode is not available: ${error}`);
    await step("failed", { error: String(error) }).catch(() => {});
  }
}
