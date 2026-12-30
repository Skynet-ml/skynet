/** Small translations that several feature files need. */
import { DateTime, id, type T3ThreadShell } from "./t3.ts";
import { LocalChatError, type ChatStatus, type ChatSummary, type ModelChoice, type PermissionMode } from "./types.ts";

const PERMISSION_MODES: ReadonlySet<string> = new Set(["approval-required", "auto-accept-edits", "auto", "full-access"]);

/** Fails when the caller gives no mode: T3 would then use full-access. */
export function requirePermissionMode(mode: PermissionMode | undefined): PermissionMode {
  if (mode === undefined || !PERMISSION_MODES.has(mode)) {
    throw new LocalChatError("invalid", `A permission mode is required, not ${JSON.stringify(mode)}.`);
  }
  return mode;
}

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

export function toSummary(thread: T3ThreadShell, folder: string): ChatSummary {
  return {
    id: thread.id,
    folder,
    title: thread.title,
    status: toStatus(thread.status),
    model: fromModelSelection(thread.modelSelection),
    permissionMode: thread.runtimeMode,
    interactionMode: thread.interactionMode,
    branch: thread.branch,
    worktreePath: thread.worktreePath,
    archived: thread.archivedAt !== null,
    pinned: (thread.pinnedAt ?? null) !== null,
    needsAnswer: thread.pendingRuntimeRequest !== null,
    lastError: thread.lastError ?? null,
    parentId: thread.lineage.parentThreadId,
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
