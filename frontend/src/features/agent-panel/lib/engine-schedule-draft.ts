/** The editor's text fields for one scheduled task of the local chat engine, and the task that they make. */
import type {
  ModelChoice,
  ScheduledTaskInfo,
  ScheduledTaskInput,
  ScheduleDedupe,
  ScheduleDestination,
  ScheduleFilter,
  ScheduleRuleInput,
  ScheduleWorkspace,
} from "@/features/local-engine/types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { localSlot } from "../../../shared/lib/schedule-rule.ts";

export type ScheduleMode = ScheduleRuleInput["type"];
export type FilterOp = ScheduleFilter["op"];

export interface FilterDraft {
  /** Only for React's list; the engine does not get it. */
  key: string;
  path: string;
  op: FilterOp;
  value: string;
}

export interface TaskDraft {
  id: string | null;
  title: string;
  prompt: string;
  enabled: boolean;
  folder: string;
  chatId: string | null;
  destination: ScheduleDestination;
  sendMode: "queue" | "auto";
  workspace: ScheduleWorkspace["type"];
  /** Empty means the project's default branch. */
  baseRef: string;
  startFromOrigin: boolean;
  worktreePath: string;
  model: ModelChoice | null;
  permissionMode: ScheduledTaskInput["permissionMode"];
  interactionMode: ScheduledTaskInput["interactionMode"];
  gateScript: string;
  mode: ScheduleMode;
  minutes: number | "";
  time: string;
  /** Sunday is 0, as in the engine. */
  weekdays: readonly number[];
  /** A `YYYY-MM-DDTHH:MM` wall time of this computer. */
  runAt: string;
  signed: boolean;
  signatureHeader: string;
  signatureEncoding: "hex" | "base64";
  signaturePrefix: string;
  /** Write only: the engine never gives a stored secret back. */
  secret: string;
  maxAgeMinutes: number | "";
  replayKey: string;
  coalesceKey: string;
  coalesceWindow: number | "";
  filters: readonly FilterDraft[];
}

export type DraftProblem =
  | "incomplete"
  | "checkout"
  | "interval"
  | "time"
  | "date"
  | "date_gap"
  | "max_age"
  | "replay_key"
  | "coalesce_key"
  | "coalesce_window"
  | "filter"
  | "signature_header"
  | "secret";

export const MAX_FILTERS = 16;
export const DEFAULT_WEBHOOK_PROMPT = "Handle this webhook:\n{{body}}";
export const EVERY_DAY: readonly number[] = [0, 1, 2, 3, 4, 5, 6];

const REQUEST_PATH = /^(?:body|headers|query)(?:\.\s*[^.\s][^.]*)*$/;
const HEADER = /^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,200}$/;

export const EMPTY_DRAFT: TaskDraft = {
  id: null,
  title: "",
  prompt: "",
  enabled: true,
  folder: "",
  chatId: null,
  destination: "new_thread",
  sendMode: "queue",
  workspace: "worktree",
  baseRef: "",
  startFromOrigin: true,
  worktreePath: "",
  model: null,
  permissionMode: "full-access",
  interactionMode: "default",
  gateScript: "",
  mode: "fixed_time",
  minutes: 15,
  time: "09:00",
  weekdays: [1, 2, 3, 4, 5],
  runAt: "",
  signed: false,
  signatureHeader: "x-hub-signature-256",
  signatureEncoding: "hex",
  signaturePrefix: "sha256=",
  secret: "",
  maxAgeMinutes: "",
  replayKey: "",
  coalesceKey: "",
  coalesceWindow: "",
  filters: [],
};

const localTime = (iso: string) =>
  localSlot(new Date(iso), Intl.DateTimeFormat().resolvedOptions().timeZone);

/** The next full hour, as the first date of a one-time task. */
export function nextHour(now: number): string {
  const hour = 60 * 60_000;
  return localTime(new Date((Math.floor(now / hour) + 1) * hour).toISOString());
}

/** The fields that show a saved task. */
export function taskDraft(task: ScheduledTaskInfo): TaskDraft {
  const { rule, workspace } = task;
  const draft: TaskDraft = {
    ...EMPTY_DRAFT,
    id: task.id,
    title: task.title,
    prompt: task.prompt,
    enabled: task.enabled,
    folder: task.folder,
    chatId: task.chatId,
    destination: task.destination,
    sendMode: task.sendMode,
    workspace: workspace.type,
    baseRef: workspace.type === "worktree" ? workspace.baseRef : "",
    startFromOrigin: workspace.type === "worktree" ? (workspace.startFromOrigin ?? false) : true,
    worktreePath: workspace.type === "existing_worktree" ? workspace.worktreePath : "",
    model: task.model,
    permissionMode: task.permissionMode,
    interactionMode: task.interactionMode,
    gateScript: task.gateScript ?? "",
    mode: rule.type,
  };
  if (rule.type === "interval") return { ...draft, minutes: rule.everyMs / 60_000 };
  if (rule.type === "fixed_time") {
    return {
      ...draft,
      time: rule.time.padStart(5, "0"),
      weekdays: rule.weekdays.length ? rule.weekdays : EVERY_DAY,
    };
  }
  if (rule.type === "once") return { ...draft, runAt: localTime(rule.at) };
  return {
    ...draft,
    signed: rule.signature !== null,
    ...(rule.signature && {
      signatureHeader: rule.signature.header,
      signatureEncoding: rule.signature.encoding,
      signaturePrefix: rule.signature.prefix,
    }),
    maxAgeMinutes: rule.maxAgeMinutes ?? "",
    replayKey: rule.dedupe.replayKey ?? "",
    coalesceKey: rule.dedupe.coalesceKey ?? "",
    coalesceWindow: rule.dedupe.coalesceWindowSeconds ?? "",
    filters: rule.filters.map((each, index) => ({
      key: `saved-${index}`,
      path: each.path,
      op: each.op,
      value: typeof each.value === "string" ? each.value : (each.value ?? []).join(", "),
    })),
  };
}

// Fields that only make sense together move together.
const GROUPS: ReadonlyArray<ReadonlyArray<keyof TaskDraft>> = [
  ["title"],
  ["prompt"],
  ["enabled"],
  ["permissionMode"],
  ["interactionMode"],
  ["sendMode"],
  ["gateScript"],
  ["model"],
  ["folder", "chatId", "destination"],
  ["workspace", "baseRef", "startFromOrigin", "worktreePath"],
  ["mode", "minutes", "time", "weekdays", "runAt"],
  ["signed", "signatureHeader", "signatureEncoding", "signaturePrefix"],
  ["maxAgeMinutes"],
  ["replayKey", "coalesceKey", "coalesceWindow"],
  ["filters"],
];
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** Follow a change that came while the editor is open. What the user changed stays. */
export function rebaseDraft(base: TaskDraft, draft: TaskDraft, next: TaskDraft): TaskDraft {
  const merged: Record<string, unknown> = { ...draft };
  for (const group of GROUPS) {
    if (!group.every((field) => same(draft[field], base[field]))) continue;
    for (const field of group) merged[field] = next[field];
  }
  return merged as unknown as TaskDraft;
}

/** Whether a duplicate key takes something from the request, so two requests can differ. */
function validKey(template: string): boolean {
  const holes = [...template.matchAll(/\{\{([^{}]*)\}\}/g)];
  const rest = template.replace(/\{\{([^{}]*)\}\}/g, "");
  return (
    holes.length > 0 &&
    holes.every(([, path = ""]) => path.trim() === "request" || REQUEST_PATH.test(path.trim())) &&
    !rest.includes("{{") &&
    !rest.includes("}}")
  );
}

const whole = (value: number | "", least: number, most: number) =>
  value === "" || (Number.isInteger(value) && value >= least && value <= most);

function parseFilters(drafts: readonly FilterDraft[]): ScheduleFilter[] | null {
  const filters: ScheduleFilter[] = [];
  for (const { path, op, value } of drafts) {
    const at = path.trim();
    if (!REQUEST_PATH.test(at)) return null;
    if (op === "exists") {
      filters.push({ path: at, op });
    } else if (op === "in") {
      const values = value.split(",").map((each) => each.trim()).filter(Boolean);
      if (values.length === 0) return null;
      filters.push({ path: at, op, value: values });
    } else {
      if (value === "") return null;
      filters.push({ path: at, op, value });
    }
  }
  return filters;
}

function dedupeOf(draft: TaskDraft): ScheduleDedupe {
  return {
    ...(draft.replayKey.trim() && { replayKey: draft.replayKey.trim() }),
    ...(draft.coalesceKey.trim() && { coalesceKey: draft.coalesceKey.trim() }),
    ...(draft.coalesceWindow !== "" && { coalesceWindowSeconds: draft.coalesceWindow }),
  };
}

/** The rule of the draft, or what is wrong with it. `saved` is the task as the engine has it now. */
function draftRule(draft: TaskDraft, saved: ScheduledTaskInfo | null): ScheduleRuleInput | DraftProblem {
  if (draft.mode === "interval") {
    const everyMs = Math.round(Number(draft.minutes) * 60_000);
    return Number.isSafeInteger(everyMs) && everyMs >= 60_000 ? { type: "interval", everyMs } : "interval";
  }
  if (draft.mode === "fixed_time") {
    if (!draft.time) return "time";
    const days = draft.weekdays.length ? draft.weekdays : EVERY_DAY;
    return { type: "fixed_time", time: draft.time, weekdays: [...days].sort((a, b) => a - b) };
  }
  if (draft.mode === "once") {
    // The saved moment keeps its seconds, and its side of a repeated hour.
    if (saved?.rule.type === "once" && localTime(saved.rule.at) === draft.runAt) return saved.rule;
    const at = new Date(draft.runAt);
    if (Number.isNaN(at.getTime())) return "date";
    const iso = at.toISOString();
    return localTime(iso) === draft.runAt ? { type: "once", at: iso } : "date_gap";
  }
  const stored = saved?.rule.type === "webhook" ? saved.rule : null;
  if (!whole(draft.maxAgeMinutes, 1, 1440)) return "max_age";
  if (draft.replayKey.trim() && !validKey(draft.replayKey)) return "replay_key";
  if (draft.coalesceKey.trim() && !validKey(draft.coalesceKey)) return "coalesce_key";
  if (!whole(draft.coalesceWindow, 10, 3600)) return "coalesce_window";
  const filters = parseFilters(draft.filters);
  if (!filters) return "filter";
  const header = draft.signatureHeader.trim();
  if (draft.signed && !HEADER.test(header)) return "signature_header";
  const secret = draft.secret.trim();
  if (draft.signed && !secret && !(stored && saved?.webhook?.hasSecret)) return "secret";
  const dedupe = dedupeOf(draft);
  return {
    type: "webhook",
    signature: draft.signed
      ? {
          header,
          encoding: draft.signatureEncoding,
          prefix: draft.signaturePrefix,
          ...(secret && { secret }),
        }
      : null,
    maxAgeMinutes: draft.maxAgeMinutes === "" ? null : draft.maxAgeMinutes,
    // What did not change stays out, so a second editor's change is not undone.
    ...(stored && same(stored.dedupe, dedupe) ? {} : { dedupe }),
    ...(stored && same(stored.filters, filters) ? {} : { filters }),
  };
}

function draftWorkspace(
  draft: TaskDraft,
  saved: ScheduledTaskInfo | null,
  defaultBranch: string,
): ScheduleWorkspace {
  // A saved task can hold more than the form shows, for example extra repositories.
  const kept = saved?.workspace.type === draft.workspace ? saved.workspace : null;
  if (draft.workspace === "root") return { ...kept, type: "root" };
  if (draft.workspace === "existing_worktree") {
    return { ...kept, type: "existing_worktree", worktreePath: draft.worktreePath.trim() };
  }
  return {
    ...kept,
    type: "worktree",
    baseRef: draft.baseRef.trim() || defaultBranch,
    startFromOrigin: draft.startFromOrigin,
  };
}

/** The task to save, or the first thing that is wrong. */
export function draftInput(
  draft: TaskDraft,
  saved: ScheduledTaskInfo | null,
  defaultBranch: string,
): { input: ScheduledTaskInput } | { problem: DraftProblem } {
  const { model } = draft;
  if (!draft.title.trim() || !draft.prompt.trim() || !draft.folder || !model) return { problem: "incomplete" };
  if (draft.workspace === "existing_worktree" && !draft.worktreePath.trim()) return { problem: "checkout" };
  const rule = draftRule(draft, saved);
  if (typeof rule === "string") return { problem: rule };
  return {
    input: {
      ...(draft.id && { id: draft.id }),
      title: draft.title.trim(),
      prompt: draft.prompt.trim(),
      enabled: draft.enabled,
      folder: draft.folder,
      chatId: draft.destination === "new_thread" ? null : draft.chatId,
      destination: draft.destination,
      sendMode: draft.sendMode,
      workspace: draftWorkspace(draft, saved, defaultBranch),
      model,
      permissionMode: draft.permissionMode,
      interactionMode: draft.interactionMode,
      gateScript: draft.gateScript.trim() || null,
      rule,
    },
  };
}
