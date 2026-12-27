import { execFile, spawn as nodeSpawn, type ChildProcess, type SpawnOptions } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import type { AppTraits, DriverClient, DriverResult } from "./agent-computer";

// The connection to cua-driver. The app starts one embedded daemon
// (`cua-driver serve --embedded`), which owns the agent cursor overlay, and one
// MCP client (`cua-driver mcp --embedded`) that talks to it over a private
// socket. Both are children of this app, so macOS checks this app's
// Accessibility and Screen Recording permissions, not the driver's.

const PROTOCOL_VERSION = "2025-06-18";
const SOCKET_WAIT_MS = 10_000;
const CALL_TIMEOUT_MS = 60_000;

type Spawn = (command: string, args: string[], options: SpawnOptions) => ChildProcess;

/**
 * Find the cua-driver binary.
 *
 * Args:
 *   env: The environment; CUA_DRIVER_PATH wins.
 *   exists: The file check; tests replace it.
 *
 * Returns:
 *   The binary's path, or null when it is not installed.
 */
export function findDriver(env: NodeJS.ProcessEnv = process.env, exists: (file: string) => boolean = isExecutable): string | null {
  const candidates = [env.CUA_DRIVER_PATH, path.join(os.homedir(), ".local", "bin", "cua-driver"), "/Applications/CuaDriver.app/Contents/MacOS/cua-driver"];
  return candidates.find((file): file is string => Boolean(file) && exists(file as string)) ?? null;
}

function isExecutable(file: string): boolean {
  try {
    fs.accessSync(file, fs.constants.X_OK);
    return fs.statSync(file).isFile();
  } catch {
    return false;
  }
}

/** Read one key of an app's Info.plist with plutil; null when the plist does not have the key. Any other failure rejects. */
function plistValue(appPath: string, key: string, format: "json" | "raw"): Promise<string | null> {
  // An iPad app on a Mac has its Info.plist in WrappedBundle, and no Contents folder.
  const wrapped = path.join(appPath, "WrappedBundle", "Info.plist");
  const file = fs.existsSync(wrapped) ? wrapped : path.join(appPath, "Contents", "Info.plist");
  return new Promise((resolve, reject) => {
    execFile("/usr/bin/plutil", ["-extract", key, format, "-o", "-", file], { timeout: 5_000 }, (err, stdout, stderr) => {
      if (!err) resolve(stdout.trim());
      // plutil exits with 1 for every failure, so only its text tells a missing key from a failed read.
      else if (stderr.includes("No value at that key path")) resolve(null);
      else reject(err);
    });
  });
}

/** Read an app's bundle id from its Info.plist. */
export async function bundleIdOf(appPath: string): Promise<string | undefined> {
  return (await plistValue(appPath, "CFBundleIdentifier", "raw").catch(() => null)) || undefined;
}

const traitsByPath = new Map<string, Promise<AppTraits | null>>();

/** Read what an app's Info.plist says about its category; null when the read fails. A good answer stays until this app quits. */
export function readTraits(appPath: string): Promise<AppTraits | null> {
  let traits = traitsByPath.get(appPath);
  if (!traits) {
    traits = Promise.all([plistValue(appPath, "CFBundleURLTypes", "json"), plistValue(appPath, "CFBundleDocumentTypes", "json"), plistValue(appPath, "LSApplicationCategoryType", "raw")]).then(
      ([urls, documents, category]) => parseTraits(urls, documents, category),
      () => {
        traitsByPath.delete(appPath);
        return null;
      },
    );
    traitsByPath.set(appPath, traits);
  }
  return traits;
}

const SCRIPT_TYPES = ["public.shell-script", "public.unix-executable", "com.apple.terminal.shell-script"];
const SCRIPT_EXTENSIONS = ["command", "sh"];

/**
 * Tell from Info.plist values whether an app is a browser or a developer tool.
 *
 * Args:
 *   urls: CFBundleURLTypes as JSON, or null.
 *   documents: CFBundleDocumentTypes as JSON, or null.
 *   category: LSApplicationCategoryType, or null.
 *
 * Returns:
 *   The traits.
 */
export function parseTraits(urls: string | null, documents: string | null, category: string | null): AppTraits {
  const has = (entry: Record<string, unknown>, key: string, wanted: string[]) => {
    const values = entry[key];
    return Array.isArray(values) && values.some((v) => typeof v === "string" && wanted.includes(v.toLowerCase()));
  };
  return {
    // Rank "None" means that the app takes links but does not offer to open them, as VLC does for streams.
    browser: entries(urls).some((e) => e.LSHandlerRank !== "None" && has(e, "CFBundleURLSchemes", ["http", "https"])),
    developer:
      category === "public.app-category.developer-tools" ||
      entries(documents).some((e) => has(e, "LSItemContentTypes", SCRIPT_TYPES) || has(e, "CFBundleTypeExtensions", SCRIPT_EXTENSIONS)),
  };
}

function entries(json: string | null): Record<string, unknown>[] {
  try {
    const list: unknown = JSON.parse(json ?? "[]");
    return Array.isArray(list) ? list.filter((e): e is Record<string, unknown> => typeof e === "object" && e !== null) : [];
  } catch {
    return [];
  }
}

interface Waiter {
  resolve: (value: unknown) => void;
  reject: (err: Error) => void;
  timer: ReturnType<typeof setTimeout>;
}

/** A line-delimited JSON-RPC client over a child's stdin and stdout (MCP stdio). */
export class JsonRpcStdio {
  private nextId = 1;
  private buffer = "";
  private readonly waiters = new Map<number, Waiter>();
  private closedError: Error | null = null;

  constructor(private readonly child: ChildProcess) {
    child.stdout?.setEncoding("utf8");
    child.stdout?.on("data", (chunk: string) => this.onData(chunk));
    child.on("exit", (code, signal) => this.close(new Error(`cua-driver stopped (${signal ?? code}).`)));
    child.on("error", (err) => this.close(err));
    child.stdin?.on("error", (err) => this.close(err));
  }

  /** True after the child stopped. */
  get closed(): boolean {
    return this.closedError !== null;
  }

  /**
   * Send a request and wait for its answer.
   *
   * Args:
   *   method: The JSON-RPC method.
   *   params: Its parameters.
   *   timeoutMs: How long to wait.
   *
   * Returns:
   *   The result. A JSON-RPC error, a timeout or a stopped child rejects.
   */
  request(method: string, params: unknown, timeoutMs = CALL_TIMEOUT_MS): Promise<unknown> {
    if (this.closedError) return Promise.reject(this.closedError);
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.waiters.delete(id);
        reject(new Error(`cua-driver did not answer ${method} in ${Math.round(timeoutMs / 1000)} s.`));
      }, timeoutMs);
      this.waiters.set(id, { resolve, reject, timer });
      this.write({ jsonrpc: "2.0", id, method, params });
    });
  }

  /** Send a notification (no answer). */
  notify(method: string, params?: unknown): void {
    this.write({ jsonrpc: "2.0", method, ...(params === undefined ? {} : { params }) });
  }

  private write(message: unknown): void {
    this.child.stdin?.write(`${JSON.stringify(message)}\n`);
  }

  private onData(chunk: string): void {
    this.buffer += chunk;
    let newline: number;
    while ((newline = this.buffer.indexOf("\n")) >= 0) {
      const line = this.buffer.slice(0, newline).trim();
      this.buffer = this.buffer.slice(newline + 1);
      if (line) this.onLine(line);
    }
  }

  private onLine(line: string): void {
    let message: { id?: unknown; method?: unknown; result?: unknown; error?: { message?: unknown } };
    try {
      message = JSON.parse(line) as typeof message;
    } catch {
      return;
    }
    if (typeof message.method === "string") {
      // A request from the server: answer ping, refuse the rest. Notifications need no answer.
      if (message.id === undefined || message.id === null) return;
      if (message.method === "ping") this.write({ jsonrpc: "2.0", id: message.id, result: {} });
      else this.write({ jsonrpc: "2.0", id: message.id, error: { code: -32601, message: "Method not found" } });
      return;
    }
    if (typeof message.id !== "number") return;
    const waiter = this.waiters.get(message.id);
    if (!waiter) return;
    this.waiters.delete(message.id);
    clearTimeout(waiter.timer);
    if (message.error) waiter.reject(new Error(String(message.error.message ?? "cua-driver error")));
    else waiter.resolve(message.result);
  }

  /** Fail every open request and stop the child. */
  close(err: Error = new Error("cua-driver closed.")): void {
    if (this.closedError) return;
    this.closedError = err;
    for (const waiter of this.waiters.values()) {
      clearTimeout(waiter.timer);
      waiter.reject(err);
    }
    this.waiters.clear();
    if (this.child.exitCode === null && !this.child.killed) this.child.kill();
  }
}

/**
 * The real driver: it starts on the first call and starts again after a crash.
 */
export class CuaDriver implements DriverClient {
  private starting: Promise<JsonRpcStdio> | null = null;
  private daemon: ChildProcess | null = null;
  private rpc: JsonRpcStdio | null = null;
  private closed = false;
  private dir: string | null = null;

  constructor(
    private readonly binary: string,
    private readonly options: {
      hostBundleId?: string;
      log?: (line: string) => void;
      spawn?: Spawn;
      socketWaitMs?: number;
    } = {},
  ) {}

  async call(tool: string, args: Record<string, unknown>): Promise<DriverResult> {
    const rpc = await this.connect();
    const result = (await rpc.request("tools/call", { name: tool, arguments: args })) as DriverResult | null;
    if (!result || !Array.isArray(result.content)) throw new Error(`cua-driver gave no result for ${tool}.`);
    return result;
  }

  private connect(): Promise<JsonRpcStdio> {
    if (this.closed) return Promise.reject(new Error("cua-driver closed."));
    const current = this.starting;
    if (current) {
      return current.then((rpc) => {
        if (!rpc.closed) return rpc;
        // Only the first waiter starts it again; the others wait for that start.
        if (this.starting === current) this.starting = null;
        return this.connect();
      });
    }
    this.starting = this.start().catch((err: Error) => {
      this.starting = null;
      this.stopChildren();
      throw err;
    });
    return this.starting;
  }

  private async start(): Promise<JsonRpcStdio> {
    const spawn = this.options.spawn ?? nodeSpawn;
    this.stopChildren();
    // A Unix socket path must be under 104 bytes on macOS, so it goes in a short private folder.
    this.dir = fs.mkdtempSync(path.join(os.tmpdir(), "skcu-"));
    fs.chmodSync(this.dir, 0o700);
    const socket = path.join(this.dir, "d.sock");
    const env: NodeJS.ProcessEnv = { ...process.env, CUA_DRIVER_EMBEDDED: "1" };
    const hostArgs: string[] = [];
    if (this.options.hostBundleId) {
      env.CUA_DRIVER_HOST_BUNDLE_ID = this.options.hostBundleId;
      hostArgs.push("--host-bundle-id", this.options.hostBundleId);
    }
    const daemon = spawn(this.binary, ["serve", "--embedded", "--socket", socket, ...hostArgs], { env, stdio: ["ignore", "ignore", "pipe"] });
    this.daemon = daemon;
    daemon.stderr?.on("data", (chunk: Buffer) => this.options.log?.(`cua-driver: ${String(chunk).trim().slice(0, 500)}`));
    daemon.on("exit", (code, signal) => {
      this.options.log?.(`cua-driver daemon stopped (${signal ?? code})`);
      if (this.daemon === daemon) this.daemon = null;
    });
    // Without a listener, a daemon that cannot start (a removed binary) would crash the app.
    let failed: Error | null = null;
    daemon.on("error", (err) => {
      this.options.log?.(`cua-driver daemon failed: ${err.message}`);
      failed = err;
    });
    await waitForSocket(socket, this.options.socketWaitMs ?? SOCKET_WAIT_MS, () => {
      if (this.closed) throw new Error("cua-driver closed.");
      if (failed) throw failed;
      if (daemon.exitCode !== null || daemon.signalCode) throw new Error(`cua-driver stopped at start (${daemon.signalCode ?? daemon.exitCode}).`);
    });
    if (this.closed) throw new Error("cua-driver closed.");
    const client = spawn(this.binary, ["mcp", "--embedded", "--socket", socket], { env, stdio: ["pipe", "pipe", "pipe"] });
    client.stderr?.on("data", (chunk: Buffer) => this.options.log?.(`cua-driver mcp: ${String(chunk).trim().slice(0, 500)}`));
    const rpc = new JsonRpcStdio(client);
    this.rpc = rpc;
    // The client lives as long as the daemon; when one stops, the next call starts both again.
    daemon.once("exit", () => rpc.close(new Error("cua-driver stopped.")));
    await rpc.request("initialize", { protocolVersion: PROTOCOL_VERSION, capabilities: {}, clientInfo: { name: "skynet-desktop", version: "1" } }, SOCKET_WAIT_MS);
    rpc.notify("notifications/initialized");
    return rpc;
  }

  private stopChildren(): void {
    this.rpc?.close();
    this.rpc = null;
    if (this.daemon && this.daemon.exitCode === null && !this.daemon.killed) this.daemon.kill();
    this.daemon = null;
    if (this.dir) fs.rmSync(this.dir, { recursive: true, force: true });
    this.dir = null;
  }

  /**
   * Stop the driver for good, for quit. It signals both children before it
   * returns, also during a start, because quit does not wait for the promise.
   */
  async close(): Promise<void> {
    this.closed = true;
    this.stopChildren();
    await this.starting?.catch(() => undefined);
  }
}

/** Wait until the socket exists. `check` throws when the wait has no more sense. */
async function waitForSocket(socket: string, timeoutMs: number, check: () => void): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    check();
    if (fs.existsSync(socket)) return;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  throw new Error("cua-driver did not start in time.");
}
