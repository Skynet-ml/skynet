/** Small translations that several feature files need. */
import { activeOrderKeyAt, activeThreadSortKey, DateTime, effectiveSnoozed, hasUnseenCompletion, id, latestResultCompletedAt, presentThreadShell, resolveThreadCurrentPullRequestLink, resolveThreadProviderStack, resolveThreadPullRequestBadge, type T3ThreadShell } from "./t3.ts";
import { LocalChatError, type ChatPull, type ChatStatus, type ChatSummary, type ModelChoice, type PermissionMode } from "./types.ts";

/** The first one allows the least. */
const PERMISSION_MODES: readonly string[] = ["approval-required", "auto-accept-edits", "auto", "full-access"];

/** Fails when the caller gives no mode: T3 would then use full-access. */
export function requirePermissionMode(mode: PermissionMode | undefined): PermissionMode {
  if (mode === undefined || !PERMISSION_MODES.includes(mode)) {
    throw new LocalChatError("invalid", `A permission mode is required, not ${JSON.stringify(mode)}.`);
  }
  return mode;
}

export const isStricter = (mode: PermissionMode, than: PermissionMode): boolean => PERMISSION_MODES.indexOf(mode) < PERMISSION_MODES.indexOf(than);

export const newCommandId = () => id<never>(`skynet:${crypto.randomUUID()}`);

export const origin = { createdBy: "user", creationSource: "web" } as const;

export function toModelSelection(model: ModelChoice): T3ThreadShell["modelSelection"] {
  return {
    instanceId: id(model.account),
    model: model.model,
    ...(model.options ? { options: Object.entries(model.options).map(([key, value]) => ({ id: key, value })) } : {}),
  };
}

export function fromModelSelection(selection: T3ThreadShell["modelSelection"]): ModelChoice {
  return {
    account: selection.instanceId,
    model: selection.model,
    ...(selection.options ? { options: Object.fromEntries(selection.options.map((option) => [option.id, option.value])) } : {}),
  };
}

export function toStatus(status: T3ThreadShell["status"]): ChatStatus {
  switch (status) {
    case "preparing":
    case "starting":
      return "starting";
    case "running":
    case "waiting":
    case "queued":
    case "failed":
      return status;
    // The last turn ended, or there was none.
    case "idle":
    case "completed":
    case "interrupted":
    case "cancelled":
    case "rolled_back":
      return "idle";
    default:
      unknownKind("chat status", status);
      return "idle";
  }
}

/** A question, an approval or a failure after the snooze brings a chat back before its time, as in T3. */
function wakesAt(thread: T3ThreadShell): string | null {
  if (!thread.snoozedUntil) return null;
  const now = new Date().toISOString();
  return effectiveSnoozed(presentThreadShell(id("local"), thread), { now }) ? DateTime.formatIso(thread.snoozedUntil) : null;
}

/** T3 sets its read mark with the first message of a chat. Only `opens` tells that Skynet sent one. */
function isUnread(thread: T3ThreadShell): boolean | null {
  if (!thread.opens || !thread.lastVisitedAt) return null;
  const result = latestResultCompletedAt(thread);
  // T3 sets this exact time for "mark as unread", also after a turn that the user stopped.
  const marked = !!result && DateTime.toEpochMillis(result) - DateTime.toEpochMillis(thread.lastVisitedAt) === 1;
  return marked || hasUnseenCompletion(presentThreadShell(id("local"), thread));
}

/** A group has its own section in Skynet, so T3's rule that keeps the chats of a group together has no effect here. */
export function orderKeyOf(thread: T3ThreadShell): string | null {
  if (thread.archivedAt !== null || thread.settledOverride === "settled") return null;
  // A pinned chat that nobody moved comes after the moved ones, the newest first.
  if (thread.pinnedAt) return thread.pinOrderKey ?? `~${activeOrderKeyAt(DateTime.toEpochMillis(thread.createdAt))}`;
  return activeThreadSortKey(presentThreadShell(id("local"), thread));
}

function toPull(links: NonNullable<T3ThreadShell["pullRequests"]>): ChatPull | null {
  const badge = resolveThreadPullRequestBadge(links);
  const link = badge && resolveThreadCurrentPullRequestLink(links);
  if (!badge || !link) return null;
  return {
    number: link.number,
    title: link.snapshot?.title ?? null,
    state: badge.state,
    others: badge.kind === "pull-request" ? badge.others : 0,
    layers: badge.kind === "stack" ? badge.layers : null,
  };
}

/** T3 uses the pull request of the branch only while no link is current. */
function branchPull({ pullRequests, branchPullRequest }: T3ThreadShell): string | undefined {
  return resolveThreadCurrentPullRequestLink(pullRequests ?? []) ? undefined : branchPullRequest?.url;
}

/** The accounts that T3's row shows before the chat's own. `runtime` is null because `model` names the chat's choice, not what runs. */
function earlierAccounts(thread: T3ThreadShell): string[] {
  const { providerInstanceHistory = [], modelSelection } = thread;
  return resolveThreadProviderStack({ providerInstanceHistory, modelSelection, runtime: null }).slice(0, -1);
}

export function toSummary(thread: T3ThreadShell, folder: string, noProject = false, runningTerminals = 0): ChatSummary {
  const earlier = earlierAccounts(thread);
  const ofBranch = branchPull(thread);
  return {
    id: thread.id,
    folder,
    ...(noProject ? { noProject } : {}),
    title: thread.title,
    status: toStatus(thread.status),
    model: fromModelSelection(thread.modelSelection),
    permissionMode: thread.runtimeMode,
    interactionMode: thread.interactionMode,
    branch: thread.branch,
    worktreePath: thread.worktreePath,
    pull: toPull(thread.pullRequests ?? []),
    ...(ofBranch ? { branchPull: ofBranch } : {}),
    ...(thread.issues?.length ? { issues: thread.issues.map(({ displayKey, title }) => ({ key: displayKey, title })) } : {}),
    ...(runningTerminals ? { runningTerminals } : {}),
    ...(thread.runningSubagentCount ? { runningSubagents: thread.runningSubagentCount } : {}),
    ...(earlier.length ? { earlierAccounts: earlier } : {}),
    archived: thread.archivedAt !== null,
    pinned: (thread.pinnedAt ?? null) !== null,
    done: thread.settledOverride === "settled",
    autoDone: (thread.autoSettleDisabledAt ?? null) === null,
    wakesAt: wakesAt(thread),
    group: thread.group?.name ?? null,
    tags: thread.tags ?? [],
    needsAnswer: thread.pendingRuntimeRequest !== null,
    unread: isUnread(thread),
    orderKey: orderKeyOf(thread),
    lastError: thread.lastError ?? null,
    parentId: thread.lineage.parentThreadId,
    sideChat: thread.lineage.sideChat === true,
    started: thread.latestRunId !== null || thread.latestUserMessageAt !== null,
    createdAt: DateTime.formatIso(thread.createdAt),
    updatedAt: DateTime.formatIso(thread.updatedAt),
  };
}

/**
 * The last branch of each switch over a closed T3 kind. A kind that a new T3 adds is not `never`,
 * so the typecheck fails here. A shipped app that meets one writes its name and goes on.
 */
export function unknownKind(where: string, value: never): string {
  const item = value as string | { readonly kind?: string; readonly type?: string };
  const name = typeof item === "string" ? item : (item.kind ?? item.type ?? "without a name");
  console.warn(`T3 sent an unknown ${where}: ${name}`);
  return name;
}
