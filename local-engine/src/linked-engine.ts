/**
 * A direct session with the engine of a linked computer. The link itself only reads one chat at a time, so a list of
 * chats, an answer and a new chat need a session of their own. T3 gives one only over a link with full access.
 * The code and the session's key stay in memory: they are never stored, logged or returned.
 */
import { createHash } from "node:crypto";
import { existsSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { T3Connection } from "./connection.ts";
import { unknownKind } from "./ids.ts";
import { PendingImports } from "./pending-imports.ts";
import { PortForwards } from "./port-forward.ts";
import { Shell } from "./shell.ts";
import { WS_METHODS, id } from "./t3.ts";
import { LocalChatError, type LinkedChatProblem, type LinkedPort, type MovedChatProblem } from "./types.ts";

export interface LinkedEngine {
  readonly environmentId: string;
  readonly name: string;
  readonly connection: T3Connection;
  readonly shell: Shell;
  /** The chats that were imported there from here and can still have full access. Not set without a state folder. */
  readonly pending?: PendingImports;
}

export const linkedProblem = (reason: LinkedChatProblem, cause?: unknown): LocalChatError =>
  new LocalChatError("refused", `The linked computer did not do it: ${reason}.`, { ...(cause === undefined ? {} : { cause }), reason });

type T3Reason = "disabled" | "unknown_link" | "expired" | "rejected" | "unreachable" | "thread_not_found" | "incompatible";

export function readProblem(reason: T3Reason): MovedChatProblem {
  switch (reason) {
    case "unreachable":
      return "offline";
    case "disabled":
    case "unknown_link":
    case "expired":
    case "rejected":
      return "not_linked";
    case "thread_not_found":
      return "gone";
    case "incompatible":
      return "old_app";
    default:
      unknownKind("moved chat problem", reason);
      return "offline";
  }
}

/** The address must answer as the linked computer, so another one never gets the code. */
export async function answersAs(url: string, environmentId: string): Promise<boolean> {
  try {
    const response = await fetch(new URL("/.well-known/t3/environment", url), { redirect: "error", signal: AbortSignal.timeout(5_000) });
    return response.ok && ((await response.json()) as { environmentId?: unknown }).environmentId === environmentId;
  } catch {
    return false;
  }
}

const IMPORTS = "skynet-linked-imports-";
/** How soon an unfinished import is tried again, for example when its computer was off. Each wait doubles the next one. */
const RETRY_MS = 10_000;
const LONGEST_RETRY_MS = 5 * 60_000;
/** How long the end of a link waits for an unfinished import. */
const LONGEST_FINISH_MS = 15_000;

class LinkedEngines {
  readonly #here: T3Connection;
  readonly #open = new Map<string, Promise<LinkedEngine>>();
  readonly #forwards = new Map<string, PortForwards>();
  /** Where the unfinished imports of each computer are kept. */
  stateFolder: string | undefined;
  #closed = false;
  #recovering = false;
  /** A call came while a recovery ran, and its link can be missing in the list that the recovery read. */
  #recoverAgain = false;
  #retryTimer: NodeJS.Timeout | undefined;
  #retryMs = RETRY_MS;

  constructor(here: T3Connection) {
    this.#here = here;
    here.onState((state) => {
      if (state !== "closed") return;
      this.#closed = true;
      clearTimeout(this.#retryTimer);
      for (const environmentId of new Set([...this.#open.keys(), ...this.#forwards.keys()])) this.close(environmentId);
    });
  }

  /** One session for each computer. Before each use the link must still stand, because the session outlives it. */
  async open(environmentId: string): Promise<LinkedEngine> {
    const known = this.#open.get(environmentId);
    if (known) {
      const engine = await known;
      if (engine.connection.state === "connected") {
        const problem = await this.#linkProblem(environmentId);
        if (problem) {
          if (problem === "not_linked") this.close(environmentId);
          throw linkedProblem(problem);
        }
        return engine;
      }
      if (this.#open.get(environmentId) === known) this.#drop(environmentId);
    }
    const current = this.#open.get(environmentId);
    if (current) return current;
    const made = this.#pair(environmentId);
    this.#open.set(environmentId, made);
    made.catch((error: unknown) => {
      if (this.#open.get(environmentId) !== made) return;
      this.#open.delete(environmentId);
      if (error instanceof LocalChatError && error.reason === "not_linked") void this.#closeWithoutLink(environmentId);
    });
    const engine = await made;
    // The link or the app can end while the session starts.
    if (this.#closed || this.#open.get(environmentId) !== made) {
      this.#end(engine);
      throw linkedProblem("not_linked");
    }
    return engine;
  }

  /** The id comes from the other computer, so it is no part of a path. */
  #importsFile(environmentId: string): string | undefined {
    return this.stateFolder && join(this.stateFolder, `${IMPORTS}${createHash("sha256").update(environmentId).digest("hex").slice(0, 32)}.json`);
  }

  /** An import there did not end, so chats there can still have the full access that T3 gives them. */
  hasUnfinishedImport(environmentId: string): boolean {
    const file = this.#importsFile(environmentId);
    return file !== undefined && existsSync(file);
  }

  /**
   * Opens each linked computer that has an unfinished import, which lowers the mode of its chats. It tries again while
   * a linked computer has one. Call it at the start, after an import and after a new link.
   */
  recover(): void {
    this.#retryMs = RETRY_MS;
    this.#startRecovery();
  }

  #startRecovery(): void {
    if (this.#closed) return;
    this.#recoverAgain = this.#recovering;
    if (this.#recovering) return;
    clearTimeout(this.#retryTimer);
    this.#recovering = true;
    void this.#recoverOnce().catch(() => true).then((again) => {
      this.#recovering = false;
      if (this.#recoverAgain) return this.#startRecovery();
      if (!again || this.#closed) return;
      this.#retryTimer = setTimeout(() => this.#startRecovery(), this.#retryMs).unref();
      this.#retryMs = Math.min(this.#retryMs * 2, LONGEST_RETRY_MS);
    });
  }

  async #recoverOnce(): Promise<boolean> {
    const { stateFolder } = this;
    if (stateFolder === undefined || !existsSync(stateFolder)) return false;
    if (!readdirSync(stateFolder).some((name) => name.startsWith(IMPORTS) && name.endsWith(".json"))) return false;
    const { links } = await this.#here.call(WS_METHODS.peerLinksList, {});
    // For another link only a new one helps, and a new link calls `recover`.
    const waiting = links.filter(({ environmentId, access, status }) => access === "full-access" && status !== "expired" && this.hasUnfinishedImport(environmentId));
    const again = await Promise.all(
      waiting.map(async ({ environmentId }) => {
        try {
          (await this.open(environmentId)).pending?.retry();
        } catch {
          // Each refusal can pass. Each try reads the list again, so a link that ended gets no more of them.
        }
        return this.hasUnfinishedImport(environmentId);
      }),
    );
    return again.includes(true);
  }

  /** Call it before a link ends, because nothing here can change those chats afterwards. The record stays when it fails. */
  async finishImport(environmentId: string): Promise<void> {
    if (!this.hasUnfinishedImport(environmentId)) return;
    const end = new AbortController();
    const finish = async () => {
      const { pending } = await this.open(environmentId);
      while (pending && !pending.confirmed && !end.signal.aborted) {
        pending.retry();
        await sleep(200);
      }
    };
    await Promise.race([finish().catch(() => {}), sleep(LONGEST_FINISH_MS, undefined, { signal: end.signal }).catch(() => {})]);
    end.abort();
  }

  /** The ports of that computer that are open here. They stay when the session starts again, and end with the link. */
  forwards(environmentId: string): PortForwards {
    let forwards = this.#forwards.get(environmentId);
    if (!forwards) this.#forwards.set(environmentId, (forwards = new PortForwards(async () => (await this.open(environmentId)).connection)));
    return forwards;
  }

  /** The open ports of all linked computers. */
  ports(): LinkedPort[] {
    return [...this.#forwards].flatMap(([environmentId, forwards]) => forwards.list().map((port) => ({ environmentId, ...port })));
  }

  /** The link can end while no session is open, and then its ports end too. A refusal alone can pass, so the link answers. */
  async #closeWithoutLink(environmentId: string): Promise<void> {
    const problem = await this.#linkProblem(environmentId).catch(() => null);
    if (problem === "not_linked" && !this.#open.has(environmentId)) this.close(environmentId);
  }

  close(environmentId: string): void {
    this.#forwards.get(environmentId)?.closeAll();
    this.#forwards.delete(environmentId);
    this.#drop(environmentId);
  }

  #drop(environmentId: string): void {
    const engine = this.#open.get(environmentId);
    this.#open.delete(environmentId);
    engine?.then((one) => this.#end(one), () => {});
  }

  #end({ connection, shell, pending }: LinkedEngine): void {
    pending?.close();
    shell.close();
    void connection.close();
  }

  /** The link answers for a chat that does not exist, so nothing is read. */
  async #linkProblem(environmentId: string): Promise<MovedChatProblem | null> {
    try {
      await this.#here.call(WS_METHODS.peerLinksThreadItem, { environmentId: id<never>(environmentId), threadId: id<never>("skynet-link-check"), itemId: id<never>("skynet-link-check") });
    } catch (error) {
      if (!(error instanceof LocalChatError) || error.t3Tag !== "PeerLinkThreadReadError") throw error;
      const problem = readProblem((error.cause as { readonly reason: T3Reason }).reason);
      return problem === "gone" ? null : problem;
    }
    return null;
  }

  async #pair(environmentId: string): Promise<LinkedEngine> {
    const answer = await this.#here.call(WS_METHODS.peerLinksPairClient, { environmentId: id<never>(environmentId) }).catch((error: unknown) => {
      // T3 knows no such link, or the link expired.
      if (error instanceof LocalChatError && error.t3Tag === "PeerLinkError") throw linkedProblem("not_linked", error.cause);
      throw error;
    });
    if (answer.type === "unsupported") {
      const { reason } = answer;
      switch (reason) {
        case "link_access":
          throw linkedProblem("needs_full_access");
        case "version":
          throw linkedProblem("old_app");
        case "refused":
          throw linkedProblem("not_linked");
        case "unreachable":
          throw linkedProblem("offline");
        default:
          unknownKind("linked computer answer", reason);
          throw linkedProblem("offline");
      }
    }
    for (const url of answer.urls) {
      if (!(await answersAs(url, environmentId))) continue;
      let connection: T3Connection;
      try {
        connection = await T3Connection.connect({ httpBaseUrl: url, credential: answer.credential });
      } catch {
        // The code works once, so no other address can take it now. The cause can name the request, so it stays out.
        throw linkedProblem("offline");
      }
      const shell = new Shell(connection);
      let pending: PendingImports | undefined;
      try {
        await shell.ready();
        const file = this.#importsFile(environmentId);
        pending = file ? new PendingImports({ connection, shell }, file) : undefined;
      } catch (error) {
        shell.close();
        void connection.close();
        throw error;
      }
      return { environmentId, name: answer.label, connection, shell, ...(pending ? { pending } : {}) };
    }
    throw linkedProblem("offline");
  }
}

const all = new WeakMap<T3Connection, LinkedEngines>();

/** The sessions belong to the connection of this computer's engine and end with it. */
export function linkedEngines(here: T3Connection): LinkedEngines {
  let engines = all.get(here);
  if (!engines) all.set(here, (engines = new LinkedEngines(here)));
  return engines;
}

const PREFIX = "link:";

/** The id of a chat on a linked computer. `movedChat` takes it in the place of a chat of this computer. */
export const linkedChatId = (environmentId: string, threadId: string): string => `${PREFIX}${encodeURIComponent(environmentId)}:${encodeURIComponent(threadId)}`;

export function readLinkedChatId(chatId: string): { readonly environmentId: string; readonly threadId: string } | null {
  if (!chatId.startsWith(PREFIX)) return null;
  const parts = chatId.slice(PREFIX.length).split(":");
  if (parts.length !== 2 || !parts[0] || !parts[1]) throw new LocalChatError("invalid", "The id of the chat does not fit.");
  try {
    return { environmentId: decodeURIComponent(parts[0]), threadId: decodeURIComponent(parts[1]) };
  } catch {
    throw new LocalChatError("invalid", "The id of the chat does not fit.");
  }
}
