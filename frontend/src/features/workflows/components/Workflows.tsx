"use client";

import { msg } from "@/shared/lib/messages";
import * as React from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { cn } from "@/shared/lib/utils";
import { BackLink } from "@/shared/ui/back-link";
import { CountPill } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import {
  Check,
  FileCode,
  FlowArrow,
  FunnelSimple,
  GearSix,
  Play,
  Plus,
  WarningCircle,
  type Icon,
} from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Input } from "@/shared/ui/primitives/input";
import { SearchField } from "@/shared/ui/search-field";
import { Segmented } from "@/shared/ui/segmented";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { fileName, isFileName } from "../lib/steps";
import type {
  FileActions,
  Load,
  OpenItem,
  RunActions,
  WorkflowFile,
  WorkflowQuestion,
  WorkflowRun,
  WorkflowRunDetail,
} from "../types";
import { FileView, type FileDraft } from "./FileView";
import { IconAction, Problems, RowBones, StateMark } from "./parts";
import { RunView } from "./RunView";
import { SettingsDialog } from "./SettingsDialog";
import { StartDialog } from "./StartDialog";

type Tab = "waiting" | "runs" | "files";
const TABS: Tab[] = ["waiting", "runs", "files"];

export interface WorkflowsProps {
  runs: WorkflowRun[];
  /** Every question of the runs, answered ones too. */
  questions: WorkflowQuestion[];
  files: WorkflowFile[];
  /** The file whose last save was refused, and why. */
  refused?: Pick<WorkflowFile, "name" | "problems"> | null;
  /** The folder that holds the files. */
  directory: string;
  /** The text of a new file. */
  template: string;
  load: Load;
  onReload: () => void;
  open: OpenItem | null;
  onOpen: (item: OpenItem | null) => void;
  /** The open run; null while it loads. */
  detail: WorkflowRunDetail | null;
  detailLoad: Load;
  actions: RunActions & FileActions;
}

/** Reasons wait here, so they stay when the user reads another run. */
function useReasons() {
  const [reasons, setReasons] = React.useState<Record<string, Record<string, string>>>({});
  return (runId: string) => ({
    reasons: reasons[runId] ?? {},
    setReason: (name: string, reason: string) =>
      setReasons((all) => ({ ...all, [runId]: { ...all[runId], [name]: reason } })),
  });
}

export function Workflows({
  runs,
  questions,
  files,
  refused,
  directory,
  template,
  load,
  onReload,
  open,
  onOpen,
  detail,
  detailLoad,
  actions,
}: WorkflowsProps) {
  const reasonsOf = useReasons();
  const [drafts, setDrafts] = React.useState<Record<string, FileDraft | undefined>>({});
  const [tab, setTab] = React.useState<Tab>("waiting");
  const [query, setQuery] = React.useState("");
  const [workflow, setWorkflow] = React.useState<string | null>(null);
  const [showSkipped, setShowSkipped] = React.useState(false);
  const [naming, setNaming] = React.useState(false);
  /** The workflows that the user can start in the open dialog. */
  const [starting, setStarting] = React.useState<string[] | null>(null);
  const maySave = usePairedMay("POST /local/engine/v1/workflows/saveFile");
  const mayStart = usePairedMay("POST /local/engine/v1/workflows/start");
  const [settings, setSettings] = React.useState(false);

  const questionOf = (run: WorkflowRun) =>
    questions.find((question) => question.runId === run.id && !question.answer);
  const needsYou = (run: WorkflowRun) =>
    run.status === "paused" || (run.status === "waiting" && questionOf(run) !== undefined);

  const listed = runs.filter((run) => showSkipped || run.status !== "skipped");
  const waiting = listed.filter(needsYou);
  const needle = query.trim().toLowerCase();
  const matches = (words: string) => words.toLowerCase().includes(needle);
  const shownRuns = (tab === "waiting" ? waiting : listed)
    .filter(
      (run) =>
        (!workflow || run.workflow === workflow) &&
        matches(`${run.title} ${run.workflow} ${questionOf(run)?.title ?? ""}`),
    )
    // The longest wait comes first; other runs show the newest first.
    .sort((a, b) =>
      tab === "waiting"
        ? a.updatedAt.localeCompare(b.updatedAt)
        : b.startedAt.localeCompare(a.startedAt),
    );
  const shownFiles = files.filter((file) =>
    matches(`${file.name} ${file.workflows.map((w) => w.name).join(" ")}`),
  );

  const openRun = open?.kind === "run" ? runs.find((run) => run.id === open.id) : undefined;
  const openFile =
    open?.kind === "file" ? files.find((file) => file.name === open.name) : undefined;
  // A nested or new run shows here before the list has it.
  const comes = open?.kind === "run" && !openRun && load === "ready" && detailLoad !== "ready";
  const current = openRun ?? openFile ?? (comes ? open : undefined);
  const names = files.flatMap((file) => file.workflows.map(({ name }) => name));
  const refusedFor = (name: string) => (refused?.name === name ? refused.problems : []);
  const filtered = Boolean(needle) || (tab !== "files" && workflow !== null);

  const pickTab = (next: Tab) => {
    setTab(next);
    setNaming(false);
  };

  let body: React.ReactNode;
  if (load === "loading") {
    body = <LoadingState name="workflows" skeleton={<RowBones />} />;
  } else if (load === "failed") {
    body = (
      <EmptyState
        variant="compact"
        icon={WarningCircle}
        title={msg("workflows.failed")}
        description={msg("workflows.failed_more")}
        action={{ label: msg("workflows.retry"), onClick: onReload }}
      />
    );
  } else if (tab === "files" ? !shownFiles.length : !shownRuns.length) {
    body = filtered ? (
      <EmptyState
        variant="compact"
        icon={FlowArrow}
        title={msg("workflows.no_match")}
        action={{
          label: msg("workflows.clear"),
          onClick: () => {
            setQuery("");
            setWorkflow(null);
          },
        }}
      />
    ) : (
      <EmptyState
        variant="compact"
        icon={FlowArrow}
        title={msg(`workflows.empty_${tab}`)}
        description={msg(
          tab === "runs" && !files.length
            ? "workflows.empty_files_more"
            : `workflows.empty_${tab}_more`,
        )}
        action={
          tab !== "waiting" && !files.length
            ? {
                label: msg("workflows.new"),
                onClick: () => {
                  setTab("files");
                  setNaming(true);
                },
              }
            : undefined
        }
      />
    );
  } else if (tab === "files") {
    body = (
      <ul>
        {shownFiles.map((file) => (
          <FileRow
            key={file.name}
            file={file}
            unsaved={drafts[file.name] !== undefined}
            current={file === openFile}
            onOpen={() => onOpen({ kind: "file", name: file.name })}
          />
        ))}
      </ul>
    );
  } else {
    body = (
      <ul>
        {shownRuns.map((run) => (
          <RunRow
            key={run.id}
            run={run}
            question={questionOf(run)}
            current={run === openRun}
            onOpen={() => onOpen({ kind: "run", id: run.id })}
          />
        ))}
      </ul>
    );
  }

  const counts = { waiting: waiting.length, runs: listed.length, files: files.length };
  return (
    <div className="flex h-full min-h-0 w-full flex-1">
      <section
        aria-label={msg("workflows.title")}
        className={cn(
          "min-w-0 flex-col",
          current
            ? "hidden w-[22rem] shrink-0 border-e border-border/60 lg:flex"
            : "mx-auto flex w-full max-w-4xl",
        )}
      >
        <div className="flex min-h-15 items-center justify-between gap-2 px-4 pt-3 pb-2">
          <h1 className="text-lg! font-semibold">{msg("workflows.title")}</h1>
          <div className="flex items-center gap-1">
            <IconAction
              label={msg("workflows.start_title")}
              icon={Play}
              disabled={load !== "ready" || !names.length || !mayStart}
              onClick={() => setStarting(names)}
            />
            <IconAction
              label={msg("workflows.new")}
              icon={Plus}
              disabled={load !== "ready" || !maySave}
              onClick={() => {
                setTab("files");
                setNaming(true);
              }}
            />
            <IconAction
              label={msg("workflows.settings")}
              icon={GearSix}
              onClick={() => setSettings(true)}
            />
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 px-4 pb-3">
          <Segmented
            size="sm"
            fitLabels
            label={msg("workflows.title")}
            value={tab}
            onChange={pickTab}
            className={cn("w-full", !current && "md:w-96")}
            options={TABS.map((value) => ({
              value,
              label: msg(`workflows.tab_${value}`),
              trailing: load === "ready" && <CountPill>{counts[value]}</CountPill>,
            }))}
          />
          <SearchField
            value={query}
            onValueChange={setQuery}
            placeholder={msg(tab === "files" ? "workflows.search_files" : "workflows.search")}
            className="min-w-40 flex-1"
          />
          {tab !== "files" && (
            <RunFilter
              names={[...new Set(runs.map((run) => run.workflow))].sort()}
              workflow={workflow}
              setWorkflow={setWorkflow}
              showSkipped={showSkipped}
              setShowSkipped={setShowSkipped}
            />
          )}
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto border-t border-border/60">
          {tab === "files" && naming && (
            <NewFile
              taken={files.map((file) => file.name)}
              refusedFor={refusedFor}
              onCancel={() => setNaming(false)}
              onCreate={async (name) => {
                if (!(await actions.saveFile(name, template))) return false;
                setNaming(false);
                onOpen({ kind: "file", name });
                return true;
              }}
            />
          )}
          {tab === "files" && load === "ready" && files.length > 0 && (
            <p className="border-b border-border/40 px-4 py-3 text-xs text-muted-foreground">
              {/* Marks that keep the path left to right inside a Hebrew sentence. */}
              {msg("workflows.files_help", { directory: `\u2066${directory}\u2069` })}
            </p>
          )}
          {body}
        </div>
      </section>
      {current && (
        <div className="flex min-w-0 flex-1 flex-col">
          {openRun && (
            <RunView
              key={openRun.id}
              run={openRun}
              detail={detail}
              load={detailLoad}
              questions={questions.filter((question) => question.runId === openRun.id)}
              actions={actions}
              {...reasonsOf(openRun.id)}
              onBack={() => onOpen(null)}
            />
          )}
          {comes && open.kind === "run" && (
            <div className="flex flex-col gap-3 px-4 py-4">
              <BackLink label={msg("workflows.back")} onClick={() => onOpen(null)} />
              {detailLoad === "failed" ? (
                <EmptyState
                  variant="compact"
                  icon={WarningCircle}
                  title={msg("workflows.run_failed")}
                  action={{
                    label: msg("workflows.retry"),
                    onClick: () => actions.reloadRun(open.id),
                  }}
                />
              ) : (
                <LoadingState name="workflow-run" skeleton={<RowBones />} />
              )}
            </div>
          )}
          {openFile && (
            <FileView
              key={openFile.name}
              file={openFile}
              draft={drafts[openFile.name]}
              refused={refusedFor(openFile.name)}
              setDraft={(draft) => setDrafts((all) => ({ ...all, [openFile.name]: draft }))}
              actions={{
                ...actions,
                deleteFile: (name) => {
                  onOpen(null);
                  actions.deleteFile(name);
                },
              }}
              onStart={() => setStarting(openFile.workflows.map(({ name }) => name))}
              onBack={() => onOpen(null)}
            />
          )}
        </div>
      )}
      {starting && (
        <StartDialog
          names={starting}
          onClose={() => setStarting(null)}
          onStart={async (name, input) => {
            await actions.startRun(name, input);
            setStarting(null);
          }}
        />
      )}
      {settings && (
        <SettingsDialog turnOff={actions.turnOff} onClose={() => setSettings(false)} />
      )}
    </div>
  );
}

function RunFilter({
  names,
  workflow,
  setWorkflow,
  showSkipped,
  setShowSkipped,
}: {
  names: string[];
  workflow: string | null;
  setWorkflow: (name: string | null) => void;
  showSkipped: boolean;
  setShowSkipped: (show: boolean) => void;
}) {
  const mark = (on: boolean) => (
    <Check aria-hidden className={cn("size-3.5", !on && "invisible")} />
  );
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          aria-label={msg("workflows.filter")}
          className={cn("max-lg:size-11", !workflow && !showSkipped && "text-muted-foreground")}
        >
          <FunnelSimple />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="min-w-48">
        <DropdownMenuLabel>{msg("workflows.filter_workflow")}</DropdownMenuLabel>
        {[null, ...names].map((name) => (
          <DropdownMenuItem
            key={name ?? ""}
            role="menuitemradio"
            aria-checked={workflow === name}
            onSelect={() => setWorkflow(name)}
          >
            <bdi className="flex-1">{name ?? msg("workflows.filter_all")}</bdi>
            {mark(workflow === name)}
          </DropdownMenuItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuItem
          role="menuitemcheckbox"
          aria-checked={showSkipped}
          onSelect={() => setShowSkipped(!showSkipped)}
        >
          <span className="flex-1">{msg("workflows.show_skipped")}</span>
          {mark(showSkipped)}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function ListRow({
  current,
  onOpen,
  children,
}: {
  current: boolean;
  onOpen: () => void;
  children: React.ReactNode;
}) {
  return (
    <li className="border-b border-border/40">
      <button
        type="button"
        aria-current={current || undefined}
        onClick={onOpen}
        className="flex w-full cursor-pointer gap-2.5 px-4 py-3 text-start transition-colors hover:bg-accent/55 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring aria-[current]:bg-accent"
      >
        {children}
      </button>
    </li>
  );
}

/** What a run does now, or how it ended. */
function runNote(run: WorkflowRun, question: WorkflowQuestion | undefined) {
  if (question && run.status === "waiting") return question.title;
  if (run.status === "paused" && run.step) return msg("workflows.paused_at", { step: run.step });
  if ((run.status === "running" || run.status === "waiting") && run.step) return run.step;
  return msg(`workflows.state_${run.status}`);
}

function RunRow({
  run,
  question,
  current,
  onOpen,
}: {
  run: WorkflowRun;
  question: WorkflowQuestion | undefined;
  current: boolean;
  onOpen: () => void;
}) {
  const asks = run.status === "waiting" && question !== undefined;
  const state = asks ? "asks" : run.status;
  return (
    <ListRow current={current} onOpen={onOpen}>
      <StateMark state={state} label={msg(`workflows.state_${state}`)} />
      <span className="flex min-w-0 flex-1 flex-col gap-1">
        <bdi className="line-clamp-2 text-sm font-medium break-words">{run.title}</bdi>
        <span dir="auto" className="truncate text-start text-xs">
          {runNote(run, question)}
        </span>
        <span className="flex min-w-0 gap-3 text-xs text-muted-foreground">
          <bdi className="truncate">{run.workflow}</bdi>
          <span className="shrink-0">
            {msg(run.stepsDone === 1 ? "workflows.steps_one" : "workflows.steps_done", { n: run.stepsDone })}
          </span>
          <span className="ms-auto shrink-0">{formatRelativeTime(run.updatedAt)}</span>
        </span>
      </span>
    </ListRow>
  );
}

function FileRow({
  file,
  unsaved,
  current,
  onOpen,
}: {
  file: WorkflowFile;
  unsaved: boolean;
  current: boolean;
  onOpen: () => void;
}) {
  const broken = file.problems.length > 0;
  const Mark: Icon = broken ? WarningCircle : FileCode;
  return (
    <ListRow current={current} onOpen={onOpen}>
      <span className="grid size-5 shrink-0 place-items-center">
        <Mark
          aria-hidden
          className={cn("size-4", broken ? "text-[var(--danger)]" : "text-muted-foreground")}
        />
      </span>
      <span className="flex min-w-0 flex-1 flex-col gap-1">
        <span className="flex min-w-0 items-baseline gap-2">
          <bdi dir="ltr" className="truncate text-sm font-medium">
            {file.name}
          </bdi>
          {unsaved && (
            <span className="ms-auto shrink-0 text-xs text-muted-foreground">
              {msg("workflows.unsaved")}
            </span>
          )}
        </span>
        {broken && <span className="text-xs">{msg("workflows.problems")}</span>}
        {!broken && !file.workflows.length && (
          <span className="text-xs text-muted-foreground">{msg("workflows.defines_none")}</span>
        )}
        {file.workflows.map((workflow) => (
          <span key={workflow.name} className="flex flex-wrap gap-x-3 text-xs">
            <bdi>{workflow.name}</bdi>
            <bdi className="text-muted-foreground">
              {workflow.triggers.join(", ") || msg("workflows.by_hand")}
            </bdi>
          </span>
        ))}
      </span>
    </ListRow>
  );
}

function NewFile({
  taken,
  refusedFor,
  onCreate,
  onCancel,
}: {
  taken: string[];
  refusedFor: (name: string) => WorkflowFile["problems"];
  onCreate: (name: string) => Promise<boolean>;
  onCancel: () => void;
}) {
  const [input, setInput] = React.useState("");
  const [state, setState] = React.useState<"idle" | "creating" | "failed">("idle");
  const name = fileName(input);
  const exists = taken.includes(name);
  const invalid = Boolean(name) && !isFileName(name);
  const refused = refusedFor(name);
  const create = async () => {
    if (!name || exists || invalid || state === "creating") return;
    setState("creating");
    if (!(await onCreate(name).catch(() => false))) setState("failed");
  };
  return (
    <form
      className="flex flex-col gap-2 border-b border-border/40 px-4 py-3"
      onSubmit={(event) => {
        event.preventDefault();
        void create();
      }}
    >
      <div className="flex items-center gap-2">
        <Input
          autoFocus
          dir="ltr"
          value={input}
          placeholder="release.ts"
          aria-label={msg("workflows.file_name")}
          aria-invalid={exists || invalid || undefined}
          className="min-w-0 flex-1"
          onChange={(event) => {
            setInput(event.target.value);
            setState("idle");
          }}
          onKeyDown={(event) => {
            if (event.key === "Escape") onCancel();
          }}
        />
        <Button type="submit" disabled={!name || exists || invalid || state === "creating"}>
          {msg("workflows.create")}
        </Button>
        <Button type="button" variant="ghost" onClick={onCancel}>
          {msg("workflows.cancel")}
        </Button>
      </div>
      {(exists || invalid || state === "failed") && (
        <div role="alert" className="text-xs text-[var(--danger)]">
          {msg(
            exists
              ? "workflows.file_exists"
              : invalid
                ? "workflows.file_invalid"
                : refused.length
                  ? "workflows.save_refused"
                  : "workflows.save_failed",
          )}
          {state === "failed" && <Problems problems={refused} />}
        </div>
      )}
    </form>
  );
}

/** The run of a chat, in the pane beside it. */
export function ChatWorkflow({
  run,
  questions,
  detail,
  load,
  actions,
  onBack,
}: {
  run: WorkflowRun;
  questions: WorkflowQuestion[];
  detail: WorkflowRunDetail | null;
  load: Load;
  actions: RunActions;
  onBack?: () => void;
}) {
  const reasonsOf = useReasons();
  return (
    <RunView
      key={run.id}
      run={run}
      questions={questions.filter((question) => question.runId === run.id)}
      detail={detail}
      load={load}
      actions={actions}
      onBack={onBack}
      {...reasonsOf(run.id)}
    />
  );
}
