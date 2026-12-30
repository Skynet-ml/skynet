"use client";

/**
 * The host of a `component_view` artifact (SKY-1054). It checks the view's
 * JSON tree, reads the bound dataset through the bridge's Data block and
 * draws the tree with the kit's components in the app, with no generated
 * code. A bad tree goes to the pane's error notice, which can send it to the
 * agent. The keyboard flow lives here: number keys pick a label, the arrow
 * keys (in the visual direction) or J and K move between rows, Enter
 * confirms the row.
 */

import * as React from "react";

import { useWait } from "@/shared/hooks/use-wait";
import { listDatasetEntries } from "@/shared/lib/api";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { Warning } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import { WaitProgress } from "@/shared/ui/wait-progress";

import { bindArtifactDataset, bridgeApi } from "../lib/api";
import { bridgeError, type BridgeApi } from "../lib/bridge-host";
import {
  ARTIFACT_BUDGET_EVENT,
  ARTIFACT_QUESTION_EVENT,
  type ArtifactBudgetRequest,
  type ArtifactQuestion,
  type BridgeErrorCode,
  type ModelEstimate,
} from "../lib/bridge-protocol";
import type { BridgeModelCallResult } from "../lib/types";
import { AiHelpPanel } from "./AiHelpPanel";
import { DataTable } from "./DataTable";
import { FilterBar } from "./FilterBar";
import { JudgePanel } from "./JudgePanel";
import { LabelControls, parseDraft } from "./LabelControls";
import { ProgressBar } from "./ProgressBar";
import { RowViewer } from "./RowViewer";
import { ViewBones } from "./ViewBones";
import {
  hasValue,
  listOf,
  parseComponentView,
  type ComponentViewSpec,
  type LabelControl,
  type ViewError,
  type ViewNode,
} from "./schema";
import { useDatasetRows, type DatasetRow, type DatasetRows, type RowDrafts } from "./use-dataset-rows";

export type KitApi = Pick<BridgeApi, "dataRead" | "writeColumns" | "modelCall">;

export type ModelAnswer = { ok: true; text: string } | { ok: false; code: BridgeErrorCode };

export interface RowFilter {
  query: string;
  unlabeled: boolean;
}

/** What every kit component reads and does; the view's host owns it. */
export interface KitState {
  view: ComponentViewSpec;
  data: DatasetRows;
  /** The rows the filter keeps, plus the current row while it is current. */
  visible: readonly DatasetRow[];
  current: DatasetRow | null;
  /** The current row's place in `visible`, from 0; -1 with no row. */
  position: number;
  labeledCount: number;
  filter: RowFilter;
  setFilter: (filter: RowFilter) => void;
  select: (rowId: number) => void;
  move: (step: 1 | -1) => void;
  /** The value on screen: the unsaved value, else the saved one. */
  valueOf: (row: DatasetRow, column: string) => unknown;
  isLabeled: (row: DatasetRow) => boolean;
  /** Save values on the current row at once. */
  setValues: (values: Record<string, unknown>) => void;
  /** The typed text of the current row's text and number controls, before it saves. */
  drafts: Readonly<Record<string, string>>;
  setDraft: (column: string, text: string) => void;
  commitDraft: (column: string) => void;
  /** Save the typed text, then go to the next row. */
  confirm: () => void;
  callModel: (model: string, prompt: string, maxTokens: number) => Promise<ModelAnswer>;
  /** Focus the view, for a button that goes away after its click; else the focus drops to the page. */
  focusView: () => void;
}

const ERROR_KEYS: Record<ViewError["code"], MessageKey> = {
  json: "artifacts.kit.error.json",
  not_object: "artifacts.kit.error.not_object",
  version: "artifacts.kit.error.version",
  unknown_component: "artifacts.kit.error.unknown_component",
  unknown_prop: "artifacts.kit.error.unknown_prop",
  missing_prop: "artifacts.kit.error.missing_prop",
  bad_prop: "artifacts.kit.error.bad_prop",
  duplicate_column: "artifacts.kit.error.duplicate_column",
  no_controls: "artifacts.kit.error.no_controls",
  too_large: "artifacts.kit.error.too_large",
};

/**
 * Say what is wrong with a view, for the user and the agent.
 *
 * Args:
 *   error: The schema error.
 *
 * Returns:
 *   One sentence with the path and the bad name.
 */
function viewErrorText(error: ViewError): string {
  return formatMsg(ERROR_KEYS[error.code], { path: error.path, name: error.name ?? "" });
}

/**
 * Ask in the chat which of the user's own datasets the view uses.
 *
 * Args:
 *   artifactId: The artifact that has no dataset.
 *   onBound: Called after the user binds a dataset, so the view reads it.
 */
async function askForDataset(artifactId: string, onBound: () => void): Promise<void> {
  const library = await listDatasetEntries().catch(() => null);
  // Only the dataset's owner may write to it, so only owned datasets are choices.
  const own = (library?.datasets ?? []).filter((dataset) => dataset.role === "owner");
  const question: ArtifactQuestion = {
    id: `dataset:${artifactId}`,
    artifactId,
    title: msg("artifacts.question.dataset.title"),
    text: msg(own.length ? "artifacts.question.dataset.text" : "artifacts.question.dataset.empty"),
    choices: own.map((dataset) => ({ id: dataset.id, label: dataset.name })),
    choose: async (choiceId) => {
      if (!choiceId) return true;
      return bindArtifactDataset(artifactId, choiceId).then(
        () => {
          onBound();
          return true;
        },
        () => false,
      );
    },
  };
  window.dispatchEvent(new CustomEvent(ARTIFACT_QUESTION_EVENT, { detail: question }));
}

function paramsOf(error: unknown): Record<string, unknown> {
  const params = (error as { params?: unknown } | null)?.params;
  return params && typeof params === "object" ? (params as Record<string, unknown>) : {};
}

function cents(value: unknown): number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : 0;
}

function estimateOf(value: unknown): ModelEstimate | null {
  const e = value as Partial<ModelEstimate> | null;
  if (!e || typeof e !== "object" || typeof e.byok !== "boolean") return null;
  return { low_cents: cents(e.low_cents), high_cents: cents(e.high_cents), byok: e.byok };
}

const NO_DRAFTS: Readonly<Record<string, string>> = {};

const TYPING = new Set(["INPUT", "TEXTAREA", "SELECT"]);

/**
 * Say whether a key event belongs to a field or a control, not to the view.
 *
 * Args:
 *   target: The event's target.
 *   key: The pressed key.
 *
 * Returns:
 *   True for every key inside a text field or a select, and for Enter and
 *   Space on a link or a button, label choices too, so they press it.
 */
function ownKeys(target: EventTarget | null, key: string): boolean {
  const el = target as HTMLElement | null;
  if (!el || typeof el.tagName !== "string") return false;
  if (TYPING.has(el.tagName) || el.isContentEditable) return true;
  return (el.tagName === "A" || el.tagName === "BUTTON") && (key === "Enter" || key === " ");
}

/**
 * Find the control that the number keys drive.
 *
 * Args:
 *   controls: The view's controls.
 *
 * Returns:
 *   The first single, multi or yes-or-no control, or undefined.
 */
function keyControl(controls: readonly LabelControl[]): LabelControl | undefined {
  return controls.find((c) => c.control === "single" || c.control === "multi" || c.control === "yes_no");
}

/**
 * The value that a number key gives a control.
 *
 * Args:
 *   c: The control.
 *   n: The key's number, from 1.
 *   now: The control's value on screen.
 *
 * Returns:
 *   The new value, or undefined when the key has no choice.
 */
function keyValue(c: LabelControl, n: number, now: unknown): unknown {
  if (c.control === "yes_no") return n === 1 ? true : n === 2 ? false : undefined;
  const option = c.options?.[n - 1];
  if (option === undefined) return undefined;
  if (c.control === "single") return option;
  const picked = listOf(now);
  return picked.includes(option) ? picked.filter((o) => o !== option) : [...picked, option];
}

/**
 * Split a row's typed text into the values to save and the text that is not valid.
 *
 * Args:
 *   drafts: The row's typed text, by column.
 *   controls: The view's controls.
 *   only: Look at this column only, when set.
 *
 * Returns:
 *   The values to save and the columns whose text is not valid.
 */
function splitDrafts(
  drafts: Readonly<Record<string, string>>,
  controls: readonly LabelControl[],
  only?: string,
): { values: Record<string, unknown>; invalid: string[] } {
  const entries: Array<[string, unknown]> = [];
  const invalid: string[] = [];
  for (const c of controls) {
    if (!Object.hasOwn(drafts, c.column) || (only !== undefined && c.column !== only)) continue;
    const value = parseDraft(drafts[c.column]!, c);
    if (value !== undefined) entries.push([c.column, value]);
    else invalid.push(c.column);
  }
  return { values: Object.fromEntries(entries), invalid };
}

function matches(row: DatasetRow, query: string): boolean {
  const q = query.trim().toLocaleLowerCase();
  if (!q) return true;
  return Object.values(row.values).some((value) => {
    const text = typeof value === "string" ? value : JSON.stringify(value ?? "");
    return text.toLocaleLowerCase().includes(q);
  });
}

/** A short centered message for a state of the whole view. */
function KitMessage({ children, action }: { children: React.ReactNode; action?: React.ReactNode }) {
  return (
    <div role="status" className="flex flex-col items-start gap-2 p-4 text-sm text-muted-foreground">
      <p>{children}</p>
      {action}
    </div>
  );
}

/**
 * Draw a `component_view` artifact.
 *
 * Args:
 *   content: The view's JSON text.
 *   title: The artifact's title, the view's name when the view has no title.
 *   artifactId: The saved artifact, whose dataset the view reads and writes.
 *   onError: Shows an error in the pane's notice, with its send-to-agent button.
 *   api: The bridge routes; tests pass a fake.
 */
export function ComponentView({
  content,
  title,
  artifactId,
  onError,
  api = bridgeApi,
}: {
  content: string;
  title: string;
  artifactId: string | null;
  onError: (message: string) => void;
  api?: KitApi;
}) {
  const parsed = React.useMemo(() => parseComponentView(content), [content]);
  const errorText = parsed.ok ? null : viewErrorText(parsed.error);
  React.useEffect(() => {
    if (errorText) onError(errorText);
  }, [errorText, onError]);
  if (!parsed.ok) {
    return (
      <p role="alert" className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
        <Warning className="size-4 shrink-0 text-destructive" aria-hidden />
        {msg("artifacts.kit.view_error")}
      </p>
    );
  }
  // A new artifact starts with fresh rows, saves and filter.
  return <LiveView key={artifactId ?? ""} view={parsed.view} title={title} artifactId={artifactId} api={api} />;
}

function LiveView({
  view,
  title,
  artifactId,
  api,
}: {
  view: ComponentViewSpec;
  title: string;
  artifactId: string | null;
  api: KitApi;
}) {
  const data = useDatasetRows(artifactId, api);
  const wait = useWait({
    key: "artifact-rows",
    active: data.load === "loading",
    subject: artifactId,
    failed: data.load !== "ready",
    measured: data.progress,
  });
  const [filter, setFilter] = React.useState<RowFilter>({ query: "", unlabeled: false });
  const [currentId, setCurrentId] = React.useState<number | null>(null);
  // The row the user labeled under the "not labeled" filter. A row that had its label
  // before the filter turned on is never kept (SKY-1073).
  const [keptId, setKeptId] = React.useState<number | null>(null);
  // Typed text belongs to its row, so a filter that changes the row never moves it to another row.
  // Text that was not valid when the view last closed comes back.
  const [allDrafts, setAllDrafts] = React.useState<RowDrafts>(() => data.drafts);
  const budgetOpen = React.useRef(false);
  const noticeId = React.useId();

  const valueOf = React.useCallback(
    (row: DatasetRow, column: string) => {
      const save = data.saves[row.id];
      // A conflict shows the other writer's value; the user's value waits in the row's notice.
      const unsaved = save?.code === "conflict" ? undefined : save?.values;
      // Own keys only: a column such as "toString" must not read an inherited member.
      if (unsaved && Object.hasOwn(unsaved, column)) return unsaved[column];
      return Object.hasOwn(row.values, column) ? row.values[column] : undefined;
    },
    [data.saves],
  );
  const isLabeled = React.useCallback(
    (row: DatasetRow) => hasValue(valueOf(row, view.label_column)),
    [valueOf, view.label_column],
  );

  // The current row stays in the "not labeled" list after the user labels it there,
  // so its other controls stay on screen until the user moves on.
  const visible = React.useMemo(
    () =>
      data.rows.filter(
        (row) =>
          matches(row, filter.query) &&
          ((row.id === currentId && row.id === keptId) || !filter.unlabeled || !isLabeled(row)),
      ),
    [data.rows, currentId, keptId, filter, isLabeled],
  );
  const found = visible.findIndex((row) => row.id === currentId);
  const position = found >= 0 ? found : visible.length ? 0 : -1;
  const current = position >= 0 ? visible[position]! : null;
  const labeledCount = React.useMemo(() => data.rows.filter(isLabeled).length, [data.rows, isLabeled]);

  // A filter change that drops the current row moves to the first row it keeps.
  const shownId = current?.id ?? null;
  React.useEffect(() => {
    if (shownId !== currentId) setCurrentId(shownId);
  }, [shownId, currentId]);

  const drafts = (current && allDrafts[current.id]) || NO_DRAFTS;
  const editDrafts = React.useCallback(
    (rowId: number, update: (drafts: Record<string, string>) => Record<string, string>) =>
      setAllDrafts((all) => {
        const next = { ...all };
        const row = update({ ...all[rowId] });
        if (Object.keys(row).length) next[rowId] = row;
        else delete next[rowId];
        return next;
      }),
    [],
  );
  const dropDrafts = React.useCallback(
    (rowId: number, columns: readonly string[]) =>
      editDrafts(rowId, (d) => {
        for (const column of columns) delete d[column];
        return d;
      }),
    [editDrafts],
  );

  /** Save the typed text; returns false when a field holds text that is not valid. */
  const commitDrafts = React.useCallback(
    (only?: string): boolean => {
      if (!current) return true;
      // A number out of range stays typed and unsaved; the field shows it as invalid.
      const { values, invalid } = splitDrafts(drafts, view.controls, only);
      if (Object.keys(values).length) {
        // A text or number label column saves here, so it keeps the row as a choice does.
        if (filter.unlabeled && !isLabeled(current)) setKeptId(current.id);
        data.save(current.id, values);
        dropDrafts(current.id, Object.keys(values));
      }
      return invalid.length === 0;
    },
    [current, data, drafts, dropDrafts, filter.unlabeled, isLabeled, view.controls],
  );

  // A row keeps the revision the user saw while it has typed text.
  const keepBases = data.keepBases;
  React.useEffect(() => keepBases(Object.keys(allDrafts).map(Number)), [allDrafts, keepBases]);

  // Typed text on every row goes out when the view closes, as on a move. Text that
  // is not valid stays in the row store, so the next view shows it again.
  const closeWith = React.useRef({ allDrafts, data, controls: view.controls });
  React.useEffect(() => {
    closeWith.current = { allDrafts, data, controls: view.controls };
  }, [allDrafts, data, view.controls]);
  React.useEffect(
    () => () => {
      const { allDrafts: left, data: rows, controls } = closeWith.current;
      const kept: RowDrafts = {};
      // A row that left the dataset cannot save; its text would only come back as a failed save.
      const shown = new Set(rows.rows.map((row) => row.id));
      for (const [id, rowDrafts] of Object.entries(left)) {
        if (!shown.has(Number(id))) continue;
        const { values, invalid } = splitDrafts(rowDrafts, controls);
        if (Object.keys(values).length) rows.save(Number(id), values);
        if (invalid.length) kept[Number(id)] = Object.fromEntries(invalid.map((column) => [column, rowDrafts[column]!]));
      }
      rows.keepDrafts(kept);
    },
    [],
  );

  const select = React.useCallback(
    (rowId: number) => {
      // Text that is not valid keeps the user on the row, so it is never lost.
      if (!commitDrafts()) return;
      setCurrentId(rowId);
    },
    [commitDrafts],
  );
  const move = React.useCallback(
    (step: 1 | -1) => {
      const next = visible[position + step];
      if (next) select(next.id);
    },
    [position, select, visible],
  );

  const changeFilter = React.useCallback(
    (next: RowFilter) => {
      if (next.unlabeled && !filter.unlabeled) setKeptId(null);
      setFilter(next);
    },
    [filter.unlabeled],
  );

  const setValues = React.useCallback(
    (values: Record<string, unknown>) => {
      if (!current) return;
      if (filter.unlabeled && !isLabeled(current)) setKeptId(current.id);
      dropDrafts(current.id, Object.keys(values));
      data.save(current.id, values);
    },
    [current, data, dropDrafts, filter.unlabeled, isLabeled],
  );

  const callModel = React.useCallback(
    async (model: string, prompt: string, maxTokens: number): Promise<ModelAnswer> => {
      if (!artifactId) return { ok: false, code: "unavailable" };
      try {
        const result = (await api.modelCall(artifactId, { model, prompt, max_tokens: maxTokens })) as BridgeModelCallResult;
        return { ok: true, text: typeof result?.text === "string" ? result.text : "" };
      } catch (error) {
        const mapped = bridgeError(error);
        if ((mapped.code === "budget_needed" || mapped.code === "cap_reached") && !budgetOpen.current) {
          // The chat asks for the cap; the view never sets one.
          budgetOpen.current = true;
          const done = () => {
            budgetOpen.current = false;
          };
          const params = paramsOf(error);
          const detail: ArtifactBudgetRequest =
            mapped.code === "cap_reached"
              ? { artifactId, done, kind: "cap_reached", spentCents: mapped.spent_cents ?? 0, capCents: mapped.cap_cents ?? 0 }
              : {
                  artifactId,
                  done,
                  kind: "budget_needed",
                  defaultCapCents: cents(params.default_cap_cents),
                  estimate: estimateOf(params.estimate),
                };
          window.dispatchEvent(new CustomEvent(ARTIFACT_BUDGET_EVENT, { detail }));
        }
        return { ok: false, code: mapped.code };
      }
    },
    [api, artifactId],
  );

  const regionRef = React.useRef<HTMLDivElement>(null);
  const kit: KitState = {
    view,
    data,
    visible,
    current,
    position,
    labeledCount,
    filter,
    setFilter: changeFilter,
    select,
    move,
    valueOf,
    isLabeled,
    setValues,
    drafts,
    setDraft: (column, text) => {
      if (!current) return;
      data.startDraft(current.id);
      editDrafts(current.id, (d) => ({ ...d, [column]: text }));
    },
    commitDraft: (column) => commitDrafts(column),
    confirm: () => {
      const next = visible[position + 1];
      if (next) select(next.id);
      else commitDrafts();
    },
    callModel,
    focusView: () => regionRef.current?.focus(),
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || ownKeys(event.target, event.key)) return;
    const key = event.key;
    const rtl = getActiveDir() === "rtl";
    let handled = true;
    if (key === "j" || key === "J" || key === (rtl ? "ArrowLeft" : "ArrowRight")) move(1);
    else if (key === "k" || key === "K" || key === (rtl ? "ArrowRight" : "ArrowLeft")) move(-1);
    else if (key === "Enter") kit.confirm();
    else if (/^[1-9]$/.test(key) && current) {
      const c = keyControl(view.controls);
      const value = c ? keyValue(c, Number(key), valueOf(current, c.column)) : undefined;
      // Unpicking the last choice of a multi control clears the cell.
      if (c && value !== undefined) setValues({ [c.column]: Array.isArray(value) && !value.length ? null : value });
      else handled = false;
    } else handled = false;
    if (handled) event.preventDefault();
  };

  let body: React.ReactNode;
  if (data.load === "loading") {
    body = (
      <div className={cn("flex flex-col items-center gap-4", wait && "py-10")}>
        <LoadingState
          wait={wait}
          srLabel={msg("artifacts.kit.loading_rows")}
          skeleton={
            <div className="flex flex-col gap-3">
              <ViewBones nodes={view.children} />
            </div>
          }
          className="py-0"
        />
        <WaitProgress wait={wait} label={msg("artifacts.kit.loading_rows")} />
      </div>
    );
  } else if (data.load === "unavailable") {
    body = <KitMessage>{msg("artifacts.kit.unavailable")}</KitMessage>;
  } else if (data.load === "no_dataset") {
    body = (
      <KitMessage
        action={
          artifactId && (
            <Button
              variant="outline"
              size="xs"
              onClick={() => {
                void askForDataset(artifactId, data.reload);
                kit.focusView();
              }}
            >
              {msg("artifacts.kit.pick_dataset")}
            </Button>
          )
        }
      >
        {msg("artifacts.kit.no_dataset")}
      </KitMessage>
    );
  } else if (data.load === "error") {
    body = (
      <KitMessage
        action={
          <Button
            variant="outline"
            size="xs"
            onClick={() => {
              data.reload();
              kit.focusView();
            }}
          >
            {msg("artifacts.retry")}
          </Button>
        }
      >
        {msg("artifacts.kit.load_failed")}
      </KitMessage>
    );
  } else if (data.rows.length === 0) {
    body = <KitMessage>{msg("artifacts.kit.empty")}</KitMessage>;
  } else {
    // A failed save on a row the user left must still show, or its label is lost. A conflict
    // never retries in bulk: the user chooses a value for each conflict in its row.
    const elsewhere = (id: string) => Number(id) !== current?.id;
    const failed = Object.entries(data.saves).filter(
      ([id, save]) =>
        save.status === "error" && save.code !== "not_found" && save.code !== "conflict" && elsewhere(id),
    );
    const conflicts = Object.entries(data.saves)
      .filter(([id, save]) => save.status === "error" && save.code === "conflict" && elsewhere(id))
      .map(([id]) => Number(id));
    // Only text that a field can still show counts: the row and its control must still exist.
    const shown = new Set(data.rows.map((row) => row.id));
    const typed = Object.entries(allDrafts)
      .filter(([id, drafts]) => shown.has(Number(id)) && view.controls.some((c) => Object.hasOwn(drafts, c.column)))
      .map(([id]) => Number(id))
      .filter((id) => id !== current?.id);
    const gone = Object.entries(data.saves)
      .filter(([id, save]) => save.status === "error" && save.code === "not_found" && elsewhere(id))
      .map(([id]) => Number(id));
    const open = (rowId: number) => {
      // Text that is not valid keeps the user on the row, and then the filter stays too.
      if (!commitDrafts()) return;
      // The filter may hide the row, so it shows every row again first.
      setFilter({ query: "", unlabeled: false });
      setCurrentId(rowId);
      kit.focusView();
    };
    body = (
      <>
        {failed.length > 0 && (
          <p role="alert" className="flex flex-wrap items-center gap-2 text-xs text-destructive">
            <Warning className="size-3.5 shrink-0" aria-hidden />
            <span id={`${noticeId}-failed`}>{formatMsg("artifacts.kit.save.failed_rows", { n: failed.length })}</span>
            <Button
              type="button"
              variant="outline"
              size="xs"
              aria-describedby={`${noticeId}-failed`}
              onClick={() => {
                failed.forEach(([id]) => data.retry(Number(id)));
                kit.focusView();
              }}
            >
              {msg("artifacts.retry")}
            </Button>
          </p>
        )}
        {conflicts.length > 0 && (
          <RowNotice
            text={formatMsg("artifacts.kit.save.conflict_rows", { n: conflicts.length })}
            id={`${noticeId}-conflicts`}
            onOpen={() => open(conflicts[0]!)}
          />
        )}
        {gone.length > 0 && (
          <p role="alert" className="flex flex-wrap items-center gap-2 text-xs text-destructive">
            <Warning className="size-3.5 shrink-0" aria-hidden />
            <span id={`${noticeId}-gone`}>{formatMsg("artifacts.kit.save.gone_rows", { n: gone.length })}</span>
            <Button
              type="button"
              variant="outline"
              size="xs"
              aria-describedby={`${noticeId}-gone`}
              onClick={() => {
                gone.forEach((id) => data.discard(id));
                kit.focusView();
              }}
            >
              {msg("shared.dismiss")}
            </Button>
          </p>
        )}
        {typed.length > 0 && (
          <RowNotice
            text={formatMsg("artifacts.kit.draft_rows", { n: typed.length })}
            id={`${noticeId}-drafts`}
            onOpen={() => open(typed[0]!)}
          />
        )}
        {data.total > data.rows.length && (
          <p className="text-xs text-muted-foreground">
            {formatMsg("artifacts.kit.first_rows", { shown: data.rows.length, total: data.total })}
          </p>
        )}
        <Nodes nodes={view.children} kit={kit} />
      </>
    );
  }

  return (
    <div
      // The view takes keys only while focus is inside it, so the chat's typing is safe.
      ref={regionRef}
      tabIndex={-1}
      onKeyDown={onKeyDown}
      aria-label={view.title ?? title}
      role="region"
      className="@container flex h-full min-h-0 flex-col gap-3 overflow-auto p-3 outline-none"
    >
      {body}
    </div>
  );
}

/** Show a notice about other rows, with a button that opens the first of them. */
function RowNotice({ text, id, onOpen }: { text: string; id: string; onOpen: () => void }) {
  return (
    <p role="alert" className="flex flex-wrap items-center gap-2 text-xs text-destructive">
      <Warning className="size-3.5 shrink-0" aria-hidden />
      <span id={id}>{text}</span>
      <Button type="button" variant="outline" size="xs" aria-describedby={id} onClick={onOpen}>
        {msg("artifacts.kit.open_row")}
      </Button>
    </p>
  );
}

function Nodes({ nodes, kit }: { nodes: readonly ViewNode[]; kit: KitState }) {
  return (
    <>
      {nodes.map((node, i) => (
        <Node key={i} node={node} kit={kit} />
      ))}
    </>
  );
}

function Node({ node, kit }: { node: ViewNode; kit: KitState }) {
  switch (node.type) {
    case "group":
      return (
        <div
          className={cn(
            "flex min-w-0 flex-col gap-3",
            // A phone-width pane always stacks the children in one column.
            node.direction === "row" && "@2xl:flex-row @2xl:items-start [&>*]:min-w-0 [&>*]:flex-1",
          )}
        >
          <Nodes nodes={node.children} kit={kit} />
        </div>
      );
    case "row_viewer":
      return <RowViewer node={node} kit={kit} />;
    case "label_controls":
      return <LabelControls node={node} kit={kit} />;
    case "progress":
      return <ProgressBar kit={kit} />;
    case "filter_bar":
      return <FilterBar kit={kit} />;
    case "data_table":
      return <DataTable node={node} kit={kit} />;
    case "ai_help":
      return <AiHelpPanel node={node} kit={kit} />;
    case "judge":
      return <JudgePanel node={node} kit={kit} />;
  }
}
