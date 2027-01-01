/**
 * How other devices reach the T3 server: the saved choice, a port that stays the same, and the restart that a change needs.
 * T3's desktop app does the same: it writes the choice, then starts its server again with another host.
 * Skynet's own client and its API stay on 127.0.0.1 in every case.
 */
import { readFileSync, renameSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { join } from "node:path";
import { LocalChatError, type PhoneAccessState } from "./types.ts";
import { webPortOf } from "./web-port.ts";

export interface ExposureChoice {
  /** T3 listens on every network of this computer, not only on this computer. */
  readonly network: boolean;
  /** T3 asks Tailscale Serve for an HTTPS address. */
  readonly tailscale: boolean;
  readonly tailscalePort: number;
}

/** What a browser with a pairing link can open. */
export type BrowserAccess = Pick<PhoneAccessState, "browser" | "browserTailscale">;

interface Saved extends ExposureChoice {
  readonly port?: number;
}

const FILE = "skynet-phone-access.json";
const CLOSED: ExposureChoice = { network: false, tailscale: false, tailscalePort: 443 };
/** Not T3's own 3773, so T3's desktop app keeps its port. A paired phone stores the port. */
const FIRST_PORT = 48140;
const LAST_PORT = 48199;
const LOOPBACK = "127.0.0.1";
const EVERY_NETWORK = "0.0.0.0";

export const isPort = (value: unknown): value is number => Number.isInteger(value) && (value as number) >= 1 && (value as number) <= 65_535;

function isFree(port: number, host: string): Promise<boolean> {
  return new Promise((resolve) => {
    const server = createServer();
    server.once("error", () => resolve(false));
    server.listen(port, host, () => server.close(() => resolve(true)));
  });
}

export class Exposure {
  readonly #path: string;
  #saved: Saved;
  #blocked = false;
  #browser: BrowserAccess = { browser: "none" };
  readonly #browserWatchers = new Set<() => void>();
  #asked = Promise.withResolvers<void>();
  #change: { readonly before: Saved; readonly done: PromiseWithResolvers<void>; applied: boolean } | undefined;

  constructor(baseDir: string) {
    this.#path = join(baseDir, FILE);
    this.#saved = read(this.#path);
  }

  get choice(): ExposureChoice {
    const { network, tailscale, tailscalePort } = this.#saved;
    return { network, tailscale, tailscalePort };
  }

  /** The policy of this computer refused a server that other devices can reach. The choice stays saved. */
  get blocked(): boolean {
    return this.#blocked;
  }

  /** Whether Skynet's web screens run beside this T3 server. */
  get browser(): BrowserAccess {
    return this.#browser;
  }

  setBrowser(state: BrowserAccess): void {
    this.#browser = state;
    for (const watcher of this.#browserWatchers) watcher();
  }

  watchBrowser(watcher: () => void): () => void {
    this.#browserWatchers.add(watcher);
    return () => void this.#browserWatchers.delete(watcher);
  }

  get #open(): boolean {
    return !this.#blocked && (this.#saved.network || this.#saved.tailscale);
  }

  /** What the next T3 server gets. */
  get sidecarOptions(): { readonly host: string; readonly tailscaleServePort?: number } {
    if (this.#blocked) return { host: LOOPBACK };
    const { network, tailscale, tailscalePort } = this.#saved;
    return { host: network ? EVERY_NETWORK : LOOPBACK, ...(tailscale ? { tailscaleServePort: tailscalePort } : {}) };
  }

  /** The saved port. When another program has it, the next free one for this run only, so a phone finds the old one again later. */
  async choosePort(): Promise<number | undefined> {
    const { port: saved } = this.#saved;
    const first = saved ?? FIRST_PORT;
    for (let port = first; port <= Math.max(LAST_PORT, first); port++) {
      if (!(await isFree(port, LOOPBACK)) || (this.#saved.network && !(await isFree(port, EVERY_NETWORK)))) continue;
      if (saved === undefined && !(await isFree(webPortOf(port), LOOPBACK))) continue;
      if (saved === undefined) this.#write({ ...this.#saved, port });
      return port;
    }
    return undefined;
  }

  /** Resolves when a change needs a restart of the T3 server. */
  get restartAsked(): Promise<void> {
    return this.#asked.promise;
  }

  /** Saves the choice and resolves when a T3 server runs with it. A server that cannot start with it gets the old choice back. */
  async change(next: Partial<ExposureChoice>, port: number): Promise<void> {
    if (this.#change) throw new LocalChatError("refused", "Another change of the access is not finished.");
    const before = this.#saved;
    const after = { ...before, ...next };
    if (after.network === before.network && after.tailscale === before.tailscale && after.tailscalePort === before.tailscalePort) return;
    const change = { before, done: Promise.withResolvers<void>(), applied: false };
    this.#change = change;
    try {
      if (after.network && !before.network && !(await isFree(port, EVERY_NETWORK))) {
        throw new LocalChatError("refused", "Another program uses this port on the network.", { reason: "port_in_use" });
      }
      this.#write(after);
    } catch (error) {
      this.#change = undefined;
      throw error;
    }
    this.#asked.resolve();
    await change.done.promise;
  }

  /** The T3 server is about to start, so an earlier request is served. */
  starting(): void {
    this.#asked = Promise.withResolvers<void>();
    // `change` writes the choice and asks in one step, so an open change is either in this start or still asks.
    if (this.#change && this.#saved !== this.#change.before) this.#change.applied = true;
  }

  started(): void {
    if (!this.#change?.applied) return;
    this.#change.done.resolve();
    this.#change = undefined;
  }

  /** True when the next start uses less access than the failed one, so it can run at once. */
  failed(policyRefused: boolean): boolean {
    if (policyRefused && this.#open) {
      this.#blocked = true;
      return true;
    }
    const change = this.#change;
    if (!change?.applied || policyRefused) return false;
    this.#change = undefined;
    this.#write(change.before);
    change.done.reject(new LocalChatError("refused", "The T3 server did not start with this access.", { reason: "not_started" }));
    return true;
  }

  /** The engine stops, so nobody waits for the restart. */
  close(): void {
    this.#change?.done.reject(new LocalChatError("disconnected", "The engine stopped."));
    this.#change = undefined;
  }

  #write(saved: Saved): void {
    const temporary = `${this.#path}.${process.pid}`;
    writeFileSync(temporary, JSON.stringify(saved), { mode: 0o600 });
    renameSync(temporary, this.#path);
    this.#saved = saved;
  }
}

/** A missing or damaged file means no access. */
function read(path: string): Saved {
  try {
    const file = JSON.parse(readFileSync(path, "utf8")) as Partial<Saved>;
    return {
      network: file.network === true,
      tailscale: file.tailscale === true,
      tailscalePort: isPort(file.tailscalePort) ? file.tailscalePort : CLOSED.tailscalePort,
      ...(isPort(file.port) ? { port: file.port } : {}),
    };
  } catch {
    return CLOSED;
  }
}
