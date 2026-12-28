"use client";

import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import * as React from "react";
import { toast } from "react-toastify";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useWait, WAIT_DELAY_MS } from "@/shared/hooks/use-wait";
import { rememberWait } from "@/shared/lib/wait-estimate";
import { UploadSimple } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { DATASET_UPLOAD_ACCEPT, parseDatasetFile } from "@/shared/lib/parse-dataset";

import { attachedFile, type AttachedFile } from "@/shared/ui/agent/pasted-text";
import type { Message } from "@/shared/ui/agent/model-parts";
import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";
import { draftHasChip, putDatasetChip } from "../lib/dataset-chip";
import type { WizardState } from "../lib/types";
import { rolesFields } from "../lib/wizard-write";
import type { ConfirmedLibraryDataset } from "./LibraryDatasetCard";

/** A read dataset file. It carries no column roles: the setup agent infers them (SKY-742). */
export interface ConfirmedDataset {
  fileName: string;
  rows: Array<Record<string, unknown>>;
  rowCount: number;
  columns: string[];
}

interface DatasetUploadCardProps {
  /** The agent tool call that requested the upload. */
  call: AgentToolCall;
  disabled?: boolean;
  /** The picked file goes too, so the chat can keep its original for the viewer. */
  onConfirm: (confirmed: ConfirmedDataset, file: File) => void;
}

const DATASET_FILE_ACCEPT = DATASET_UPLOAD_ACCEPT;
const DATASET_READ_WAIT = "dataset-read";

// Rows and characters per row of an uploaded dataset that the agent's note shows.
const DATASET_NOTE_SAMPLE_ROWS = 3;
const DATASET_NOTE_ROW_CHARS = 300;

/** Build the chat note that tells the setup agent a file is attached, with its columns and first rows. */
export function datasetAttachedNote(dataset: ConfirmedDataset): string {
  const sampleLines = dataset.rows
    .slice(0, DATASET_NOTE_SAMPLE_ROWS)
    .map((row) => {
      // Cut by code point, so the cut never splits a surrogate pair.
      const chars = Array.from(JSON.stringify(row));
      const line = chars.slice(0, DATASET_NOTE_ROW_CHARS).join("");
      return chars.length > DATASET_NOTE_ROW_CHARS ? `${line}…` : line;
    })
    .join("\n");
  // The agent copies column names from this note, so it must carry no
  // RTL isolate marks (U+2066-U+2069) that formatMsg adds around Latin text.
  return formatMsg("auto.features.agent.panel.components.generalistpanel.dataset_attached_note", {
    p1: dataset.fileName,
    p2: dataset.rowCount,
    // A JSON list keeps column names that hold a comma unambiguous.
    p3: JSON.stringify(dataset.columns),
    p4: sampleLines,
  }).replace(/[\u2066-\u2069]/g, "");
}

/**
 * Build the turn override for a library dataset pick.
 *
 * The chat keeps an override on every later turn, so it carries no
 * ``columns_configured``: a later upload must be able to clear it.
 */
export function libraryPickOverride(picked: ConfirmedLibraryDataset): WizardState {
  return {
    source_dataset_id: picked.sourceDatasetId,
    // The turn overrides stack across turns, so an earlier upload's id must
    // go; a run that names two datasets is refused.
    staged_dataset_id: undefined,
    dataset_ready: true,
    dataset_columns: picked.columns,
  };
}

/** The wizard writes an upload makes; the shared wizard context fits it. */
interface DatasetUploadWizard {
  setField: (key: keyof WizardState, value: WizardState[keyof WizardState], source?: "user") => void;
  clearField: (key: keyof WizardState) => void;
}

/**
 * Write an uploaded file into the wizard and build its staged event and turn override.
 *
 * Nothing here carries column roles or ``columns_configured``: the agent
 * infers the roles and its column-role tool sets both (SKY-742).
 *
 * Args:
 *   wizard: The shared wizard context, or null when no wizard is mounted.
 *   dataset: The read file.
 *   stagedDatasetId: The backend's staged id, or undefined when staging failed.
 *
 * Returns:
 *   The ``wizard:dataset-staged`` event detail, and the turn override
 *   (undefined without a staged id).
 */
export function applyDatasetUpload(
  wizard: DatasetUploadWizard | null,
  dataset: ConfirmedDataset,
  stagedDatasetId: string | undefined,
): {
  detail: {
    dataset: Array<Record<string, unknown>>;
    dataset_filename: string;
    staged_dataset_id: string | undefined;
    wizard_state: WizardState;
  };
  override: WizardState | undefined;
} {
  // A wizard mounted on /submit later hydrates the rows from the staged id
  // and reads the columns from the shared context, not from the
  // quota-fragile sessionStorage replay.
  if (stagedDatasetId && wizard) {
    wizard.setField("staged_dataset_id", stagedDatasetId, "user");
    wizard.setField("dataset_columns", dataset.columns, "user");
    wizard.setField("dataset_ready", true, "user");
  }
  // Roles set for an earlier file do not fit this one. The flag is cleared,
  // not set to false: roles the user then sets on the Data screen do not
  // write the flag, and a stale false would tell the agent to redo them.
  if (wizard) {
    // A run sends one dataset, so the upload replaces an earlier library pick.
    wizard.clearField("source_dataset_id");
    wizard.clearField("input_fields");
    wizard.clearField("expected_field");
    wizard.clearField("columns_configured");
  }
  return {
    detail: {
      dataset: dataset.rows,
      dataset_filename: dataset.fileName,
      staged_dataset_id: stagedDatasetId,
      wizard_state: { dataset_ready: true, dataset_columns: dataset.columns },
    },
    // The override stays on every later turn, so a role in it would outlive
    // the agent's own column-role call. It also drops an earlier library
    // pick's id (see libraryPickOverride).
    override: stagedDatasetId
      ? {
          staged_dataset_id: stagedDatasetId,
          source_dataset_id: undefined,
          dataset_ready: true,
          dataset_columns: dataset.columns,
        }
      : { source_dataset_id: undefined },
  };
}

/** The options a chat send takes with its note: the message's files and tagged models. */
type SendOptions = Pick<AgentMessage, "media" | "modelTags">;

/**
 * Queue chat sends that run after the next render.
 *
 * Each send reads the wizard state of that render, so a field the caller
 * clears just before it does not reach the turn (SKY-742).
 *
 * Args:
 *   send: The chat send function.
 *
 * Returns:
 *   A function that queues one note, its turn override and its send options.
 */
export function useSendAfterRender(
  send: (note: Message, override?: WizardState, options?: SendOptions) => void,
): (note: Message, override?: WizardState, options?: SendOptions) => void {
  // A queue, so two sends in one tick both go out, in order.
  const [pending, setPending] = React.useState<
    Array<{ note: Message; override?: WizardState; options?: SendOptions }>
  >([]);
  React.useEffect(() => {
    if (pending.length === 0) return;
    // Drop only what this effect sends: a send queued after this render
    // but before this effect is still in the queue.
    setPending((queue) => queue.slice(pending.length));
    for (const item of pending) send(item.note, item.override, item.options);
  }, [pending, send]);
  return React.useCallback(
    (note, override, options) => setPending((queue) => [...queue, { note, override, options }]),
    [],
  );
}

/** A confirmed dataset whose card waits in the draft; ``owner`` is the agent's tool call, if any. */
type DraftDataset = { chip: AttachedFile; owner?: string } & (
  | { kind: "upload"; dataset: ConfirmedDataset; staging: boolean; stagedId?: string }
  | { kind: "library"; picked: ConfirmedLibraryDataset }
);

/** Build the agent's context for a library pick: its name, row count and column roles. */
function libraryPickNote(picked: ConfirmedLibraryDataset): string {
  const mappingLine = picked.columns
    .map((c) => {
      const role = picked.columnRoles[c];
      if (role === "ignore") return null;
      return `- ${c} → ${role}`;
    })
    .filter(Boolean)
    .join("\n");
  return formatMsg("auto.features.agent.panel.components.generalistpanel.dataset_note", {
    p1: picked.name,
    p2: picked.rowCount,
    p3: mappingLine,
  });
}

/**
 * Hand a dataset to the wizard: by event while it is open, and through the
 * session key when it mounts later. The listener in use-unified-wizard reads
 * and clears the key on mount.
 *
 * Args:
 *   detail: The upload or library pick the wizard adopts.
 */
function handOffDataset(detail: unknown): void {
  // Persist before dispatch so the wizard can replay it after navigation.
  try {
    window.sessionStorage.setItem("wizard:staged-dataset", JSON.stringify(detail));
  } catch {
    // sessionStorage can throw under quota or private-mode policy; the
    // live event below still covers the same-page case.
  }
  window.dispatchEvent(new CustomEvent("wizard:dataset-staged", { detail }));
}

/** The dataset that waits in each chat's draft, by draft id. */
type PendingDatasets = Readonly<Record<string, DraftDataset | null>>;

/**
 * Hold a confirmed dataset in the composer draft until Send, as a PDF waits (SKY-780).
 *
 * A confirm puts one file card in the draft and stages the rows. Send
 * applies the dataset to the wizard and gives the turn override. A card the
 * user removes before Send changes nothing.
 *
 * Args:
 *   draftId: The id of the chat draft on screen. Each chat holds its own dataset.
 *   draft: The composer draft.
 *   setDraft: Changes one draft, by its id, with an update function.
 *   stage: Stages the rows on the backend; resolves to the staged id, or
 *     undefined when staging failed.
 *   wizard: The shared wizard context, or null when no wizard is mounted.
 *   onRelease: Gets the owner of a dataset whose card left the draft unsent
 *     (removed, or replaced by another dataset), so its tool card can reopen.
 *
 * Returns:
 *   ``attach`` and ``attachLibrary`` put a card in the draft; ``attach``
 *   returns the card's id, which links its stored original. ``holds``
 *   tells if a draft has the pending card. ``staging``
 *   tells if Send must wait for the rows. ``take`` applies the dataset of a
 *   draft on Send and returns its turn override, or null for no dataset.
 *   ``discard`` forgets the dataset of a deleted chat's draft.
 */
export function useDatasetDraft({
  draftId,
  draft,
  setDraft,
  stage,
  wizard,
  onRelease,
}: {
  draftId: string;
  draft: string;
  setDraft: (draftId: string, update: (draft: string) => string) => void;
  stage: (dataset: ConfirmedDataset) => Promise<string | undefined>;
  wizard: DatasetUploadWizard | null;
  onRelease?: (owner: string) => void;
}): {
  attach: (dataset: ConfirmedDataset, owner?: string, chat?: string) => string;
  attachLibrary: (picked: ConfirmedLibraryDataset, owner?: string) => void;
  holds: (draft: string) => boolean;
  staging: (draft: string) => boolean;
  /** The turn override of the draft's upload. It changes nothing; ``take`` applies the upload. */
  uploadOverride: (draft: string) => WizardState | undefined;
  take: (draft: string) => { override: WizardState | undefined } | null;
  discard: (chat: string) => void;
} {
  const [allPending, setPending] = React.useState<PendingDatasets>({});
  // Send reads the latest dataset in the same tick as a confirm or a staging end.
  const pendingRef = React.useRef<PendingDatasets>({});
  const update = React.useCallback((chat: string, next: DraftDataset | null) => {
    pendingRef.current = { ...pendingRef.current, [chat]: next };
    setPending(pendingRef.current);
  }, []);
  const discard = React.useCallback((chat: string) => {
    const { [chat]: gone, ...rest } = pendingRef.current;
    if (gone === undefined) return;
    pendingRef.current = rest;
    setPending(rest);
  }, []);
  const pending = allPending[draftId] ?? null;

  const onReleaseRef = React.useRef(onRelease);
  React.useEffect(() => {
    onReleaseRef.current = onRelease;
  }, [onRelease]);

  const putCard = React.useCallback(
    (next: DraftDataset, chat: string) => {
      const earlier = pendingRef.current[chat];
      update(chat, next);
      setDraft(chat, (draft) => putDatasetChip(draft, next.chip, earlier?.chip ?? null));
      if (earlier?.owner) onReleaseRef.current?.(earlier.owner);
    },
    [setDraft, update],
  );

  // A card the user removed from the draft drops its dataset.
  React.useEffect(() => {
    const current = pendingRef.current[draftId];
    if (!current || draftHasChip(draft, current.chip)) return;
    update(draftId, null);
    if (current.owner) onReleaseRef.current?.(current.owner);
  }, [draftId, draft, pending, update]);

  const attach = React.useCallback(
    (dataset: ConfirmedDataset, owner?: string, chat = draftId) => {
      const chip = attachedFile(dataset.fileName, datasetAttachedNote(dataset));
      const next: DraftDataset = {
        kind: "upload",
        chip,
        owner,
        dataset,
        staging: true,
      };
      putCard(next, chat);
      // Staging is best-effort: with no staged id the agent gets a clear
      // 422 on submit, and the user can attach the file again.
      void stage(dataset)
        .catch(() => undefined)
        .then((stagedId) => {
          if (pendingRef.current[chat] === next)
            update(chat, { ...next, staging: false, stagedId });
        });
      return chip.id;
    },
    [draftId, putCard, stage, update],
  );

  const attachLibrary = React.useCallback(
    (picked: ConfirmedLibraryDataset, owner?: string) =>
      putCard(
        {
          kind: "library",
          chip: attachedFile(picked.name, libraryPickNote(picked)),
          owner,
          picked,
        },
        draftId,
      ),
    [draftId, putCard],
  );

  const holds = React.useCallback((draft: string) => {
    const current = pendingRef.current[draftId];
    return Boolean(current && draftHasChip(draft, current.chip));
  }, [draftId]);

  const staging = React.useCallback(
    (draft: string) =>
      pending?.kind === "upload" && pending.staging && draftHasChip(draft, pending.chip),
    [pending],
  );

  // The turn override of the draft's upload; nothing changes until ``take``.
  // The wizard still holds the earlier file's roles then, so the override drops them (SKY-742).
  const uploadOverride = React.useCallback((draft: string): WizardState | undefined => {
    const current = pendingRef.current[draftId];
    if (current?.kind !== "upload" || !draftHasChip(draft, current.chip)) return undefined;
    return {
      ...applyDatasetUpload(null, current.dataset, current.stagedId).override,
      input_fields: undefined,
      expected_field: undefined,
      columns_configured: undefined,
    };
  }, [draftId]);

  const take = React.useCallback(
    (draft: string): { override: WizardState | undefined } | null => {
      const current = pendingRef.current[draftId];
      if (!current || !draftHasChip(draft, current.chip)) return null;
      update(draftId, null);
      if (current.kind === "library") {
        const { picked } = current;
        // By reference: the run reads the rows from ``source_dataset_id`` on
        // submit, so nothing stages.
        if (wizard) {
          // A run sends one dataset, so the pick replaces an earlier upload.
          wizard.clearField("staged_dataset_id");
          wizard.setField("source_dataset_id", picked.sourceDatasetId, "user");
          wizard.setField("dataset_columns", picked.columns, "user");
          wizard.setField("dataset_ready", true, "user");
          // Submit maps the rows with these fields, so the saved roles go in
          // with the pick; without an input and an output the agent sets them.
          const roles = rolesFields(picked.columnRoles);
          if (roles) {
            wizard.setField("input_fields", roles.input_fields, "user");
            wizard.setField("expected_field", roles.expected_field, "user");
            wizard.setField("columns_configured", true, "user");
          } else {
            wizard.clearField("input_fields");
            wizard.clearField("expected_field");
            wizard.clearField("columns_configured");
          }
        }
        // The wizard's own inputs decide the run, so the pick goes there
        // too, on the same handoff as an upload.
        handOffDataset({
          source_dataset_id: picked.sourceDatasetId,
          name: picked.name,
          columns: picked.columns,
          column_roles: picked.columnRoles,
          row_count: picked.rowCount,
        });
        return { override: libraryPickOverride(picked) };
      }
      const { detail, override } = applyDatasetUpload(wizard, current.dataset, current.stagedId);
      handOffDataset(detail);
      return { override };
    },
    [draftId, update, wizard],
  );

  return React.useMemo(
    () => ({ attach, attachLibrary, holds, staging, uploadOverride, take, discard }),
    [attach, attachLibrary, holds, staging, uploadOverride, take, discard],
  );
}

/** Read a dataset file into rows and columns. A file with no columns fails. */
export async function readDatasetFile(file: File): Promise<ConfirmedDataset> {
  const result = await parseDatasetFile(file);
  if (!result.columns.length) throw new Error("empty");
  return {
    fileName: file.name,
    rows: result.rows,
    rowCount: result.rowCount,
    columns: result.columns,
  };
}

// A dismissed toast stays in the container until its exit ends, and
// react-toastify drops a new toast with the same id meanwhile. So each loading
// toast gets its own id. The counter is module-level so a remounted panel
// (a desktop/mobile shell swap) does not reuse an id that is still closing.
let composerToastCount = 0;

/**
 * Read dataset files attached from the composer, with a toast while they read.
 *
 * A large XLSX can take seconds to read, so a loading toast shows until the
 * chat's newest read ends. A read that ends after a chat change goes to the
 * chat it started in. A read that fails shows the parse error instead.
 *
 * Args:
 *   chat: The draft id of the open chat.
 *   onRead: Gets the read dataset, its file, and the chat it started in.
 *   hold: Called when a chat's read starts; the call it returns ends with the read.
 *
 * Returns:
 *   The attach handler.
 */
export function useComposerDatasetAttach(
  chat: string,
  onRead: (confirmed: ConfirmedDataset, file: File, chat: string) => void,
  hold?: (chat: string) => () => void,
): (file: File) => void {
  // The toast of each chat's newest read. An older read of that chat has
  // another number, so it drops its result.
  const readsRef = React.useRef(new Map<string, { read: number; toastId: string }>());
  const onReadRef = React.useRef(onRead);
  React.useEffect(() => {
    onReadRef.current = onRead;
  }, [onRead]);
  React.useEffect(() => {
    const reads = readsRef.current;
    return () => {
      for (const { toastId } of reads.values()) toast.dismiss(toastId);
      reads.clear();
    };
  }, []);
  return React.useCallback(
    (file: File) => {
      const reads = readsRef.current;
      const earlier = reads.get(chat);
      const read = (earlier?.read ?? 0) + 1;
      const toastId = earlier?.toastId ?? `composer-dataset-read-${++composerToastCount}`;
      const reading = <ReadingFile key={read} size={file.size} />;
      if (!earlier) {
        toast.loading(reading, { toastId });
      } else {
        toast.update(toastId, { render: reading });
      }
      const startedAt = performance.now();
      const current = { read, toastId };
      reads.set(chat, current);
      const end = () => {
        if (reads.get(chat) !== current) return false;
        reads.delete(chat);
        toast.dismiss(toastId);
        return true;
      };
      const release = hold?.(chat);
      void readDatasetFile(file).then(
        (confirmed) => {
          const took = performance.now() - startedAt;
          if (took >= WAIT_DELAY_MS) rememberWait(DATASET_READ_WAIT, took, file.size);
          if (end()) onReadRef.current(confirmed, file, chat);
        },
        () => {
          if (end())
            toast.error(msg("auto.features.agent.panel.components.datasetuploadcard.parse_error"));
        },
      ).finally(release);
    },
    [chat, hold],
  );
}

/** The toast of a file that is read, with the time left for a large one. */
function ReadingFile({ size }: { size: number }) {
  const wait = useWait({ key: DATASET_READ_WAIT, active: true, size });
  const label = msg("auto.features.agent.panel.components.datasetuploadcard.parsing");
  return wait ? <WaitProgress wait={wait} label={label} /> : label;
}

export function DatasetUploadCard({ call, disabled, onConfirm }: DatasetUploadCardProps) {
  const reduceMotion = useReducedMotion();
  const inputRef = React.useRef<HTMLInputElement | null>(null);
  const [parsing, setParsing] = React.useState(false);
  const [fileSize, setFileSize] = React.useState(0);
  const [dragOver, setDragOver] = React.useState(false);
  const [parseError, setParseError] = React.useState<string | null>(null);
  const [confirmed, setConfirmed] = React.useState(false);
  const wait = useWait({
    key: DATASET_READ_WAIT,
    active: parsing,
    failed: !confirmed,
    size: fileSize,
  });
  const onConfirmRef = React.useRef(onConfirm);
  React.useEffect(() => {
    onConfirmRef.current = onConfirm;
  }, [onConfirm]);
  // The drop zone reaches handleFile without the disabled controls, so the
  // read itself must refuse a disabled card.
  const disabledRef = React.useRef(disabled);
  React.useEffect(() => {
    disabledRef.current = disabled;
  }, [disabled]);

  // Each read gets a number; a newer read or an unmount drops an older one,
  // so a closed card attaches nothing.
  const readRef = React.useRef(0);
  React.useEffect(
    () => () => {
      readRef.current += 1;
    },
    [],
  );

  const handleFile = React.useCallback(async (file: File) => {
    if (disabledRef.current) return;
    const readId = ++readRef.current;
    setFileSize(file.size);
    setParsing(true);
    setParseError(null);
    try {
      const read = await readDatasetFile(file);
      if (readId !== readRef.current) return;
      setConfirmed(true);
      onConfirmRef.current(read, file);
    } catch {
      if (readId !== readRef.current) return;
      setParseError(msg("auto.features.agent.panel.components.datasetuploadcard.parse_error"));
    } finally {
      if (readId === readRef.current) setParsing(false);
    }
  }, []);

  const onPickClick = React.useCallback(() => {
    inputRef.current?.click();
  }, []);

  const onInputChange = React.useCallback(
    async (e: React.ChangeEvent<HTMLInputElement>) => {
      const file = e.target.files?.[0];
      e.target.value = "";
      if (file) await handleFile(file);
    },
    [handleFile],
  );

  const onDragOver = React.useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(true);
  }, []);
  const onDragLeave = React.useCallback(() => setDragOver(false), []);
  const onDrop = React.useCallback(
    async (e: React.DragEvent) => {
      e.preventDefault();
      setDragOver(false);
      const file = e.dataTransfer.files?.[0];
      if (file) await handleFile(file);
    },
    [handleFile],
  );

  // The file card in the composer draft shows the upload (SKY-783).
  if (confirmed) return null;

  const fade = reduceMotion
    ? { initial: false, animate: { opacity: 1 }, exit: { opacity: 0 } }
    : {
        initial: { opacity: 0, y: 4 },
        animate: { opacity: 1, y: 0 },
        exit: { opacity: 0, y: -4 },
        transition: { duration: 0.18, ease: [0.2, 0.8, 0.2, 1] as const },
      };

  return (
    <div className="w-full">
      <motion.div
        layout={!reduceMotion}
        className="relative overflow-hidden rounded-md border bg-card border-primary-fill/40"
      >
        <div className="px-4 pt-3.5 pb-2.5 border-b border-primary-fill/25 bg-white/40 dark:bg-white/5">
          <div className="flex items-start gap-2.5">
            <div
              className={cn(
                "shrink-0 size-7 rounded-full inline-flex items-center justify-center",
                "bg-primary-fill text-primary-foreground",
              )}
            >
              <UploadSimple className="size-3.5" />
            </div>
            <div className="min-w-0 flex-1">
              <div className="text-[0.8125rem] font-semibold text-primary leading-tight">
                {msg("auto.features.agent.panel.components.datasetuploadcard.title")}
              </div>
            </div>
          </div>
        </div>

        <input
          ref={inputRef}
          type="file"
          accept={DATASET_FILE_ACCEPT}
          className="hidden"
          onChange={onInputChange}
          disabled={disabled || parsing}
        />

        <AnimatePresence mode="wait" initial={false}>
          {!parsing && (
            <motion.div key="empty" {...fade} className="px-4 py-3.5">
              <button
                type="button"
                onClick={onPickClick}
                onDragOver={onDragOver}
                onDragEnter={onDragOver}
                onDragLeave={onDragLeave}
                onDrop={onDrop}
                disabled={disabled}
                className={cn(
                  "group flex h-[164px] w-full flex-col items-center justify-center gap-3 rounded-md border-2 border-dashed px-4",
                  "cursor-pointer bg-muted outline-none transition-colors duration-150",
                  "focus-visible:ring-2 focus-visible:ring-ring",
                  dragOver
                    ? "border-primary bg-primary-fill/10"
                    : "border-border hover:border-foreground/25",
                  "disabled:cursor-not-allowed disabled:opacity-50",
                )}
              >
                <div className="inline-flex size-10 items-center justify-center rounded-full bg-border text-muted-foreground">
                  <UploadSimple className="size-5" />
                </div>
                <div className="text-center">
                  <div className="text-sm font-medium text-primary">
                    {msg("auto.features.agent.panel.components.datasetuploadcard.drop_label")}
                  </div>
                </div>
              </button>
              {parseError && <InlineErrorRow message={parseError} className="mt-2 py-2" />}
            </motion.div>
          )}

          {parsing && (
            <motion.div
              key="parsing"
              {...fade}
              className="px-4 py-6 flex flex-wrap items-center justify-center gap-2 text-[0.75rem] text-[#6B5B4A] dark:text-[#cfbdaa]"
            >
              <Spinner className="size-3.5" />
              {wait ? (
                <WaitProgress
                  wait={wait}
                  label={msg("auto.features.agent.panel.components.datasetuploadcard.parsing")}
                />
              ) : (
                msg("auto.features.agent.panel.components.datasetuploadcard.parsing")
              )}
            </motion.div>
          )}
        </AnimatePresence>
      </motion.div>
    </div>
  );
}
