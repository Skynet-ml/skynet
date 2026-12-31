/**
 * Moves a chat to another computer of the user, over T3's own link. T3 copies first and closes the chat
 * here only after the other computer has it, so a move that fails loses nothing.
 */
import { readAgentRequest } from "./agent-request.ts";
import { chatFolder } from "./chat-folder.ts";
import type { Context } from "./context.ts";
import { id, isMovedThreadId, linkOriginIsFenced, ORCHESTRATION, WS_METHODS, type T3ThreadShell } from "./t3.ts";
import { LocalChatError, type HandoffApi, type HandoffCode, type HandoffComputer, type HandoffFailure, type HandoffState } from "./types.ts";

type Links = Awaited<ReturnType<typeof readLinks>>;
type Target = { readonly environmentId: string; readonly projectId?: string; readonly requestId?: string };

/** A move that T3 does not have: it waits for the end of a run, T3 starts it now, or T3 refused it. */
type Own = Target & { readonly name: string } & (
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

const readLinks = ({ connection }: Context) => connection.call(WS_METHODS.peerLinksList, {});

export function createHandoff(context: Context): { readonly api: HandoffApi; close(): void } {
  const { connection, shell } = context;
  const own = new Map<string, Own>();
  /** T3 keeps the project of a failed move nowhere, and it has no start time. */
  const targets = new Map<string, Target>();
  const seenMoving = new Map<string, number>();
  const listeners = new Set<() => void>();
  /** The chats whose last start lost its answer. */
  const lost = new Set<string>();
  let closed = false;
  /** The state of the chat at the last refusal. T3 is asked again only after the chat changed. */
  const refused = new Map<string, T3ThreadShell>();

  const set = (chatId: string, next: Own | undefined) => {
    if (next) own.set(chatId, next);
    else own.delete(chatId);
    for (const listener of [...listeners]) listener();
  };

  /** T3 answers only at the end of the move, and it goes on when nobody waits for the answer. */
  function begin(chatId: string, target: Target, name: string): void {
    const before = shell.thread(chatId);
    lost.delete(chatId);
    set(chatId, { ...target, name, phase: "moving", startedAt: Date.now() });
    connection
      .call(WS_METHODS.threadHandoffStart, {
        threadId: id<never>(chatId),
        environmentId: id<never>(target.environmentId),
        ...(target.projectId ? { projectId: id<never>(target.projectId) } : {}),
        ...(target.requestId ? { turnItemId: id<never>(target.requestId) } : {}),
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

  const stopShell = shell.onChange(
    () => {
      for (const [chatId, move] of own) {
        if (move.phase !== "waiting") continue;
        let thread: T3ThreadShell;
        try {
          thread = shell.thread(chatId);
        } catch {
          own.delete(chatId);
          continue;
        }
        if (thread.handoffBlocked || refused.get(chatId) === thread) continue;
        refused.delete(chatId);
        begin(chatId, move, move.name);
      }
    },
    () => {},
  );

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
      if (!phase) return;
      if (phase.phase === "failed") {
        set(chatId, undefined);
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
    await shell.ready();
    requireFree(chatId);
    const { links } = await readLinks(context);
    const link = links.find((one) => one.environmentId === environmentId);
    if (!link) throw new LocalChatError("not_found", "This computer is not linked.");
    const target = { environmentId, ...(projectId ? { projectId } : {}) };
    // T3 itself keeps an accepted request until the agent's turn ends.
    if (requestId) {
      if ((await readAgentRequest(context, chatId, requestId)).status !== "pending") {
        throw new LocalChatError("refused", "This request has an answer.", { reason: "already_answered" });
      }
      requireFree(chatId);
      targets.set(chatId, target);
      begin(chatId, { ...target, requestId }, link.label);
      return accepted(chatId, requestId);
    }
    // Another start or a new run can come while T3 answers.
    requireFree(chatId);
    targets.set(chatId, target);
    if (shell.thread(chatId).handoffBlocked) set(chatId, { ...target, name: link.label, phase: "waiting" });
    else begin(chatId, target, link.label);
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

    async retry(chatId) {
      await shell.ready();
      const { handoff } = shell.thread(chatId);
      const target = targets.get(chatId) ?? own.get(chatId) ?? (handoff?.state === "failed" ? handoff : undefined);
      if (!target) throw new LocalChatError("not_found", "This chat has no move to try again.");
      await start(chatId, target.environmentId, "projectId" in target ? target.projectId : undefined);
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
  return {
    api,
    close() {
      closed = true;
      stopShell();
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
