/**
 * Moves a chat to another computer of the user, over T3's own link. T3 copies first and closes the chat
 * here only after the other computer has it, so a move that fails loses nothing.
 */
import { readAgentRequest } from "./agent-request.ts";
import { chatFolder } from "./chat-folder.ts";
import type { Context } from "./context.ts";
import { DateTime, id, isMovedThreadId, linkOriginIsFenced, ORCHESTRATION, WS_METHODS, type T3ThreadShell } from "./t3.ts";
import { LocalChatError, type HandoffApi, type HandoffCode, type HandoffComputer, type HandoffFailure, type HandoffState, type HandoffStep } from "./types.ts";

type Links = Awaited<ReturnType<typeof readLinks>>;
type Target = { readonly environmentId: string; readonly projectId?: string };
/** The agent's request that the user accepted, and when. `failed`: the chat already showed a refusal of it. */
type Accepted = { readonly request?: { readonly id: string; readonly at: number; readonly failed: boolean } };
/** The waits for the answer that the agent asked for. T3 does not know of them. */
export interface HeldRequests {
  holds(chatId: string, requestId: string): boolean;
  drop(chatId: string, requestId: string): void;
}

/** A move that T3 does not have: it waits for the end of a run, T3 starts it now, or T3 refused it. */
type Own = Target & Accepted & { readonly name: string } & (
    | { readonly phase: "waiting" }
    | { readonly phase: "moving"; readonly startedAt: number }
    | { readonly phase: "failed"; readonly reason: HandoffFailure }
  );

/** T3 tells the reason only in words. The first match counts; a text that is not here is `unknown`. */
const FAILURES: ReadonlyArray<readonly [RegExp, HandoffFailure]> = [
  [/merge conflict/i, "conflicts"],
  [/MiB|move limit|too large|over the .* limit/i, "too_large"],
  [/LFS/i, "lfs"],
  [/submodule|embedded git repositor|\.gitmodules/i, "submodule"],
  [/checkout already sits/i, "folder_taken"],
  [/Update (it|T3 Code|both)|version that/i, "old_app"],
  [/expired|not linked|no longer linked|lost its credential/i, "not_linked"],
  [/not a Git repository/i, "not_git"],
  [/has this repository|destination project|no project/i, "no_repository"],
  [/not answering|stopped answering|did not answer|could not reach|unreachable/i, "offline"],
];
const STILL_WORKS = /is running a turn|Background subagents are still working/;

const failureOf = (message: string): HandoffFailure => FAILURES.find(([words]) => words.test(message))?.[1] ?? "unknown";

/** The caller keeps the mode of the chat locked while it waits, so a T3 that does not answer must not hold it for long. */
const READ_TIMEOUT_MS = 10_000;

const readLinks = ({ connection }: Context) => connection.call(WS_METHODS.peerLinksList, {});

export function createHandoff(context: Context): HeldRequests & { readonly api: HandoffApi; close(): void } {
  const { connection, shell } = context;
  const own = new Map<string, Own>();
  /** T3 keeps the project of a failed move nowhere, and it has no start time. */
  const targets = new Map<string, Target>();
  const seenMoving = new Map<string, number>();
  const listeners = new Set<() => void>();
  /** The chats whose last start lost its answer. */
  const lost = new Set<string>();
  /** The chats whose start still runs. */
  const starting = new Set<string>();
  let closed = false;
  /** The state of the chat at the last refusal. T3 is asked again only after the chat changed. */
  const refused = new Map<string, T3ThreadShell>();

  const set = (chatId: string, next: Own | undefined) => {
    if (next) own.set(chatId, next);
    else own.delete(chatId);
    for (const listener of [...listeners]) listener();
  };

  // An import can bring a deleted chat back under its old id. The old move must not wait for that chat.
  const unwatch = shell.onChange(
    () => {
      for (const [chatId, move] of [...own]) if (move.phase === "waiting" && shell.isGone(chatId)) set(chatId, undefined);
    },
    () => {},
  );

  /** T3 answers only at the end of the move, and it goes on when nobody waits for the answer. */
  function begin(chatId: string, target: Target & Accepted, name: string): void {
    const before = shell.thread(chatId);
    lost.delete(chatId);
    set(chatId, { ...target, name, phase: "moving", startedAt: Date.now() });
    connection
      .call(WS_METHODS.threadHandoffStart, {
        threadId: id<never>(chatId),
        environmentId: id<never>(target.environmentId),
        ...(target.projectId ? { projectId: id<never>(target.projectId) } : {}),
        ...(target.request ? { turnItemId: id<never>(target.request.id) } : {}),
      })
      .then(
        () => set(chatId, undefined),
        (error: LocalChatError) => {
          if (!own.has(chatId)) return;
          // T3 has the move, or never got it. The chat list says which.
          if (error.code === "disconnected") {
            lost.add(chatId);
            return set(chatId, undefined);
          }
          if (STILL_WORKS.test(error.message)) {
            refused.set(chatId, before);
            return set(chatId, { ...target, name, phase: "waiting" });
          }
          set(chatId, { ...target, name, phase: "failed", reason: failureOf(error.message) });
        },
      );
  }

  function state(chatId: string): HandoffState | null {
    const { handoff } = shell.thread(chatId);
    const move = own.get(chatId);
    if (handoff?.state !== "departing") seenMoving.delete(chatId);
    switch (handoff?.state) {
      case "departed":
        return { phase: "moved", computer: handoff.label };
      case "departing": {
        const startedAt = seenMoving.get(chatId) ?? (move?.phase === "moving" ? move.startedAt : Date.now());
        seenMoving.set(chatId, startedAt);
        return { phase: "moving", computer: handoff.label, startedAt };
      }
      case "pending":
        return { phase: "waiting", computer: handoff.label };
    }
    if (move?.phase === "waiting") return { phase: "waiting", computer: move.name };
    if (move?.phase === "moving") return { phase: "moving", computer: move.name, startedAt: move.startedAt };
    if (handoff?.state === "failed") return { phase: "failed", computer: handoff.label, reason: failureOf(handoff.lastError) };
    return move ? { phase: "failed", computer: move.name, reason: move.reason } : null;
  }

  /** T3 answers only at the end of the move. Its yes to the request comes long before, and only the request tells it. */
  async function accepted(chatId: string, requestId: string): Promise<void> {
    for (;;) {
      const phase = own.get(chatId);
      const { status } = await readAgentRequest(context, chatId, requestId);
      if (status === "accepted") return;
      if (closed || (!phase && lost.has(chatId))) throw new LocalChatError("disconnected", "The connection ended before T3 answered.");
      // A run that began in the meantime makes the move wait again.
      if (!phase || phase.phase === "waiting") return;
      if (phase.phase === "failed") {
        throw new LocalChatError("refused", "T3 did not take the request.", { reason: phase.reason });
      }
      await new Promise((resolve) => setTimeout(resolve, 200));
    }
  }

  function requireFree(chatId: string): void {
    const phase = state(chatId)?.phase;
    if (phase && phase !== "failed") throw new LocalChatError("refused", "This chat moves already.");
  }

  async function start(chatId: string, environmentId: string, projectId?: string, requestId?: string): Promise<void> {
    if (starting.has(chatId)) throw new LocalChatError("refused", "This chat moves already.");
    starting.add(chatId);
    try {
      await shell.ready();
      requireFree(chatId);
      const { links } = await readLinks(context);
      const link = links.find((one) => one.environmentId === environmentId);
      if (!link) throw new LocalChatError("not_found", "This computer is not linked.");
      if (requestId && (await readAgentRequest(context, chatId, requestId)).status !== "pending") {
        throw new LocalChatError("refused", "This request has an answer.", { reason: "already_answered" });
      }
      // A move that T3 got from elsewhere can come while it answers.
      requireFree(chatId);
      const target = { environmentId, ...(projectId ? { projectId } : {}) };
      targets.set(chatId, target);
      refused.delete(chatId);
      // T3 itself would keep an accepted request until the agent's turn ends, and then move the chat with any mode.
      const before = own.get(chatId);
      const failed = before?.phase === "failed" && before.request?.id === requestId;
      set(chatId, { ...target, ...(requestId ? { request: { id: requestId, at: Date.now(), failed } } : {}), name: link.label, phase: "waiting" });
    } finally {
      starting.delete(chatId);
    }
  }

  /** Why a move cannot begin now, or the move. */
  function free(chatId: string): "busy" | "over" | Extract<Own, { readonly phase: "waiting" }> {
    // The caller can lose the answer of a start that still adds its move.
    if (starting.has(chatId)) return "busy";
    const move = own.get(chatId);
    if (!move || move.phase === "failed") return "over";
    if (move.phase === "moving") return "busy";
    let thread: T3ThreadShell;
    try {
      thread = shell.thread(chatId);
    } catch {
      own.delete(chatId);
      return "over";
    }
    // As in T3: a message after the yes wins.
    const { latestUserMessageAt } = thread;
    if (move.request && latestUserMessageAt && DateTime.toEpochMillis(latestUserMessageAt) > move.request.at) {
      set(chatId, undefined);
      return "over";
    }
    if (thread.handoffBlocked || refused.get(chatId) === thread) return "busy";
    return move;
  }

  /** Whether T3 still waits for the answer to the request. */
  async function pending(chatId: string, requestId: string): Promise<boolean> {
    try {
      return (await readAgentRequest(context, chatId, requestId)).status === "pending";
    } catch (error) {
      if (error instanceof LocalChatError && error.code === "not_found") return false;
      throw error;
    }
  }

  /** The same, and undefined when T3 does not tell. */
  async function isOpen(chatId: string, requestId: string): Promise<boolean | undefined> {
    let timer: NodeJS.Timeout | undefined;
    try {
      return await Promise.race([
        pending(chatId, requestId),
        new Promise<undefined>((resolve) => (timer = setTimeout(() => resolve(undefined), READ_TIMEOUT_MS))),
      ]);
    } catch {
      return undefined;
    } finally {
      clearTimeout(timer);
    }
  }

  async function proceed(chatId: string, step: HandoffStep): Promise<"busy" | "held" | "over"> {
    await shell.ready();
    const move = free(chatId);
    if (typeof move === "string") return move;
    const { phase: _phase, name, ...target } = move;
    if (step === "end") {
      set(chatId, { ...target, name, phase: "failed", reason: "unknown" });
      return "over";
    }
    if (step !== "start" && step !== "go") return "held";
    if (move.request) {
      // A rewind can remove the turn that asked. T3 refuses a chat that still works before it takes the request, so a move that waits again has an open one.
      const open = await isOpen(chatId, move.request.id);
      const now = free(chatId);
      if (typeof now === "string") return now;
      if (now !== move) return "busy";
      if (open === undefined) return "held";
      if (!open) {
        set(chatId, undefined);
        return "over";
      }
    }
    refused.delete(chatId);
    begin(chatId, target, name);
    if (move.request) {
      try {
        await accepted(chatId, move.request.id);
      } catch (error) {
        // The user who waits for this answer sees the reason at the request. Else the chat shows it, and so after another try.
        if (step === "start") {
          if (!move.request.failed && own.get(chatId)?.phase === "failed") set(chatId, undefined);
          throw error;
        }
      }
    }
    return "busy";
  }

  /** What Git knows of the folder. Null when the chat has no repository or Git does not answer. */
  async function code(chatId: string): Promise<HandoffCode | null> {
    try {
      const status = await connection.call(WS_METHODS.vcsRefreshStatus, { cwd: await chatFolder(context, chatId) });
      if ("omitted" in status || !status.isRepo) return null;
      const notPushed = status.hasUpstream ? status.aheadCount : (status.aheadOfDefaultCount ?? null);
      return { branch: status.refName, commitsNotPushed: notPushed, filesNotCommitted: status.workingTree.files.length };
    } catch {
      return null;
    }
  }

  const api: HandoffApi = {
    linked: async () => (await readLinks(context)).links.length > 0,

    async options(chatId) {
      await shell.ready();
      shell.thread(chatId);
      const threadId = id<never>(chatId);
      const [{ options, scratch }, { links }, { messages }, chatCode] = await Promise.all([
        connection.call(WS_METHODS.threadHandoffOptions, { threadId }),
        readLinks(context),
        connection.call(ORCHESTRATION.getThreadProjection, { threadId, fields: ["messages"] }),
        code(chatId),
      ]);
      return {
        computers: options.flatMap((option) => computers(option, links)),
        messages: messages.filter(({ role }) => role !== "system").length,
        code: scratch ? null : chatCode,
        waits: shell.thread(chatId).handoffBlocked === true,
      };
    },

    start,
    proceed,

    async retry(chatId) {
      await shell.ready();
      const { handoff } = shell.thread(chatId);
      const target = targets.get(chatId) ?? own.get(chatId) ?? (handoff?.state === "failed" ? handoff : undefined);
      if (!target) throw new LocalChatError("not_found", "This chat has no move to try again.");
      // A move with the request also takes the agent's instructions along. T3 takes an answered request no more.
      const request = own.get(chatId)?.request?.id;
      const open = request && (await pending(chatId, request));
      await start(chatId, target.environmentId, "projectId" in target ? target.projectId : undefined, open ? request : undefined);
    },

    async limit(chatId) {
      await shell.ready();
      const { linkOrigin, handoff } = shell.thread(chatId);
      if (!isMovedThreadId(chatId) || !linkOrigin || handoff || !linkOriginIsFenced(linkOrigin)) return null;
      return linkOrigin.access ?? "approval-required";
    },

    async adopt(chatId) {
      await connection.call(WS_METHODS.threadHandoffAdopt, { threadId: id<never>(chatId) });
    },

    async cancel(chatId) {
      await shell.ready();
      const { handoff } = shell.thread(chatId);
      if (own.get(chatId)?.phase === "moving" || handoff?.state === "departing") {
        throw new LocalChatError("refused", "The chat moves now.");
      }
      if (handoff?.state === "pending" || handoff?.state === "failed") {
        await connection.call(WS_METHODS.threadHandoffCancel, { threadId: id<never>(chatId) });
      }
      set(chatId, undefined);
    },

    watch(chatId, onChange, onError) {
      let last: string | undefined;
      const tell = () => {
        let next: HandoffState | null;
        try {
          next = state(chatId);
        } catch {
          // The chat is gone. Its page closes by itself.
          return;
        }
        const text = JSON.stringify(next);
        if (text === last) return;
        last = text;
        onChange(next);
      };
      listeners.add(tell);
      const stop = shell.onChange(tell, onError);
      void shell.ready().then(() => listeners.has(tell) && tell(), () => {});
      return () => {
        listeners.delete(tell);
        stop();
      };
    },
  };
  const holds = (chatId: string, requestId: string) => {
    const move = own.get(chatId);
    return move?.phase === "waiting" && move.request?.id === requestId;
  };
  return {
    api,
    holds,
    drop: (chatId, requestId) => {
      if (holds(chatId, requestId)) set(chatId, undefined);
    },
    close() {
      closed = true;
      unwatch();
    },
  };
}

type Option = {
  readonly environmentId: string;
  readonly label: string;
  readonly projectId: string | null;
  readonly reason: string | null;
  readonly projectSelectionRequired?: boolean | undefined;
  readonly projectChoices?: ReadonlyArray<{ readonly id: string; readonly title: string }> | undefined;
};

/** One line for each place that the chat can go to. A computer with the repository twice has two. */
function computers(option: Option, links: Links["links"]): ReadonlyArray<HandoffComputer> {
  const { environmentId, label } = option;
  if (option.projectChoices?.length) {
    return option.projectChoices.map((project) => ({ environmentId, projectId: project.id, name: `${label} · ${project.title}`, block: null }));
  }
  const link = links.find((one) => one.environmentId === environmentId);
  const block = () => {
    if (link?.status === "expired") return "not_linked";
    if (link?.status === "unreachable") return "offline";
    if (link?.access === "read-only") return "read_only";
    if (option.projectSelectionRequired) return "no_repository";
    return option.reason === null ? null : failureOf(option.reason);
  };
  return [{ environmentId, projectId: option.projectId, name: label, block: block() }];
}
