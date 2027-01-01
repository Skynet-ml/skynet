"use client";

import { useRouter } from "next/navigation";
import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { ChatWorkflowAgentInfo, ChatWorkflowInfo } from "@/features/local-engine/types";
import { FOCUS_RING, FOCUS_RING_INSET } from "@/shared/lib/focus-ring";
import { formatElapsed } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { chatHref } from "@/shared/ui/agent/file-mentions";
import { CopyButton } from "@/shared/ui/copy-button";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { EmptyState } from "@/shared/ui/empty-state";
import { CaretDown, FileCode, Square, WarningCircle } from "@/shared/ui/icons";
import { InlineWarningRow } from "@/shared/ui/inline-warning-row";
import { LazyCodeEditor } from "@/shared/ui/lazy-code-editor";
import { LoadingState } from "@/shared/ui/loading-state";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { Bone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { secondsBetween } from "../lib/steps";
import { IconAction, StateMark, type MarkState } from "./parts";

/** The engine tells no change of these, so an open pane asks again. */
const READ_AGAIN_MS = 5_000;

const AGENT_STATE: Record<ChatWorkflowAgentInfo["state"], MarkState> = {
  queued: "waiting",
  running: "running",
  completed: "completed",
  failed: "failed",
  stopped: "cancelled",
};

const isDone = ({ state }: ChatWorkflowAgentInfo) => state !== "queued" && state !== "running";

/** The workflows that the CLI of a chat ran by itself, newest first. */
export function useCliWorkflows(chatId: string, shown: boolean) {
  const read = React.useCallback(
    () => engineCall<ChatWorkflowInfo[]>("workflows", "ofChat", chatId),
    [chatId],
  );
  return useEngineRead(read, READ_AGAIN_MS, shown);
}

export function CliWorkflows({
  chatId,
  workflows,
  shown,
  onChange,
}: {
  chatId: string;
  workflows: ChatWorkflowInfo[];
  shown: boolean;
  onChange: () => void;
}) {
  const [script, setScript] = React.useState<ChatWorkflowInfo | null>(null);
  const [stopping, setStopping] = React.useState<string | null>(null);
  const mayStop = usePairedMay("POST /local/engine/v1/turns/stopSubagent");
  const [, tick] = React.useReducer((n: number) => n + 1, 0);
  const running = workflows.some((workflow) => workflow.running);
  React.useEffect(() => {
    if (!running || !shown) return;
    const id = window.setInterval(tick, 1000);
    return () => window.clearInterval(id);
  }, [running, shown]);
  const stop = async (id: string) => {
    setStopping(id);
    try {
      await engineCall("turns", "stopSubagent", chatId, id);
      onChange();
    } catch {
      toast.error(msg("workflows.cancel_failed"));
    }
    setStopping(null);
  };
  return (
    <section aria-label={msg("workflows.cli")} className="border-b border-border/60">
      <ul>
        {workflows.map((workflow) => {
          const state = workflow.running
            ? "running"
            : workflow.failed
              ? "failed"
              : workflow.stopped
                ? "cancelled"
                : "completed";
          const done = workflow.agents.filter(isDone).length;
          const time = elapsed(workflow.startedAt, workflow.completedAt, workflow.running);
          const loose = workflow.agents.filter((agent) => agent.phase === null);
          return (
            <li key={workflow.id} className="border-b border-border/40 px-4 py-3 last:border-b-0">
              <div className="flex items-start gap-2.5">
                <StateMark state={state} label={msg(`workflows.state_${state}`)} />
                <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                  <bdi className="text-sm font-medium break-words">
                    {workflow.name ?? msg("workflows.tab")}
                  </bdi>
                  {workflow.agents.length > 0 && (
                    <span className="text-xs text-muted-foreground tabular-nums">
                      {msg("workflows.agents_done", { done, total: workflow.agents.length })}
                    </span>
                  )}
                  {time && (
                    <span className="text-xs text-muted-foreground tabular-nums">
                      {msg(workflow.running ? "workflows.so_far" : "workflows.took", { time })}
                    </span>
                  )}
                </span>
                {workflow.hasScript && (
                  <IconAction
                    label={msg("workflows.script")}
                    icon={FileCode}
                    onClick={() => setScript(workflow)}
                  />
                )}
                {workflow.running && (
                  <IconAction
                    label={msg("workflows.stop")}
                    icon={Square}
                    disabled={!mayStop || stopping === workflow.id}
                    onClick={() => void stop(workflow.id)}
                  />
                )}
              </div>
              {workflow.phases.map(({ index, title }) => (
                <Phase
                  key={index}
                  title={title ?? formatMsg("workflows.phase", { n: index + 1 })}
                  agents={workflow.agents.filter((agent) => agent.phase === index)}
                />
              ))}
              {loose.length > 0 && <Agents agents={loose} />}
            </li>
          );
        })}
      </ul>
      {script && <ScriptDialog chatId={chatId} workflow={script} onClose={() => setScript(null)} />}
    </section>
  );
}

/** Empty when there is no start, or when the end is not known. */
function elapsed(startedAt: string | null, completedAt: string | null, running: boolean): string {
  if (!startedAt || (!completedAt && !running)) return "";
  return formatElapsed(Math.max(0, secondsBetween(startedAt, completedAt ?? undefined)));
}

/** The agents of one phase. It is open while an agent works, until the user opens or closes it. */
function Phase({ title, agents }: { title: string; agents: ChatWorkflowAgentInfo[] }) {
  const [picked, setPicked] = React.useState<boolean | null>(null);
  const id = React.useId();
  const done = agents.filter(isDone).length;
  const running = done < agents.length;
  const open = picked ?? running;
  const start = agents.flatMap(({ startedAt }) => startedAt ?? []).sort()[0] ?? null;
  const end = running ? null : (agents.flatMap(({ completedAt }) => completedAt ?? []).sort().at(-1) ?? null);
  return (
    <div className="ps-7.5 pt-2">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={() => setPicked(!open)}
        className={cn(
          "flex min-h-7 w-full items-center gap-2 text-start text-xs font-medium text-muted-foreground hover:text-foreground max-lg:min-h-11",
          FOCUS_RING_INSET,
        )}
      >
        <CaretDown
          aria-hidden
          className={cn(
            "size-3.5 shrink-0 transition-transform motion-reduce:transition-none",
            !open && "-rotate-90 rtl:rotate-90",
          )}
        />
        <bdi className="min-w-0 flex-1 break-words">{title}</bdi>
        <span className="shrink-0 font-normal tabular-nums">
          {msg("workflows.phase_done", { done, total: agents.length })}
        </span>
        <span className="shrink-0 font-normal tabular-nums empty:hidden">
          {elapsed(start, end, running)}
        </span>
      </button>
      {open && <Agents id={id} agents={agents} inPhase />}
    </div>
  );
}

function Agents({
  id,
  agents,
  inPhase = false,
}: {
  id?: string;
  agents: ChatWorkflowAgentInfo[];
  inPhase?: boolean;
}) {
  const router = useRouter();
  return (
    <ul id={id} className={cn("flex flex-col gap-1", inPhase ? "ps-5.5 pt-1" : "ps-7.5 pt-2")}>
      {agents.map(({ name, state, chatId, startedAt, completedAt, cached, detail }, n) => (
        <li key={n} className="flex items-start gap-2 text-xs">
          <StateMark
            state={AGENT_STATE[state]}
            label={msg(`workflows.state_${AGENT_STATE[state]}`)}
          />
          <span className="flex min-w-0 flex-1 flex-col pt-0.5">
            {chatId ? (
              <TooltipButton tooltip={msg("workflows.open_chat")}>
                <button
                  type="button"
                  onClick={() => router.push(chatHref(chatId))}
                  className={cn(
                    "min-w-0 self-start text-start break-words underline-offset-2 hover:underline max-lg:min-h-11",
                    FOCUS_RING,
                  )}
                >
                  <bdi>{name}</bdi>
                </button>
              </TooltipButton>
            ) : (
              <bdi className="break-words">{name}</bdi>
            )}
            {detail && (
              <span
                dir="auto"
                className={cn(
                  "truncate",
                  state === "failed" ? "text-[var(--danger)]" : "text-muted-foreground",
                )}
              >
                {detail}
              </span>
            )}
          </span>
          <span className="shrink-0 pt-0.5 text-muted-foreground tabular-nums empty:hidden">
            {cached
              ? msg("workflows.agent_cached")
              : elapsed(startedAt, completedAt, state === "running")}
          </span>
        </li>
      ))}
    </ul>
  );
}

function ScriptDialog({
  chatId,
  workflow,
  onClose,
}: {
  chatId: string;
  workflow: ChatWorkflowInfo;
  onClose: () => void;
}) {
  const [script, setScript] = React.useState<{ source: string; truncated: boolean } | "failed" | null>(null);
  const [turn, setTurn] = React.useState(0);
  React.useEffect(() => {
    let live = true;
    void engineCall<{ source: string; truncated: boolean }>("workflows", "chatScript", chatId, workflow.id).then(
      (answer) => live && setScript(answer),
      () => live && setScript("failed"),
    );
    return () => {
      live = false;
    };
  }, [chatId, workflow.id, turn]);
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-3xl">
        <DialogTitleRow title={<bdi>{workflow.name ?? msg("workflows.script")}</bdi>} />
        {script === null ? (
          <LoadingState name="workflow-script" skeleton={<Bone className="h-64 w-full" />} />
        ) : script === "failed" ? (
          <EmptyState
            variant="compact"
            icon={WarningCircle}
            title={msg("workflows.script_failed")}
            action={{
              label: msg("workflows.retry"),
              onClick: () => {
                setScript(null);
                setTurn((last) => last + 1);
              },
            }}
          />
        ) : (
          <div className="flex min-w-0 flex-col gap-3">
            {script.truncated && <InlineWarningRow message={msg("workflows.script_cut")} />}
            <div className="flex justify-end">
              <CopyButton
                text={script.source}
                ariaLabel={msg("shared.agent.copy_code")}
                copiedAriaLabel={msg("shared.agent.copied")}
              />
            </div>
            <div dir="ltr">
              <LazyCodeEditor value={script.source} onChange={() => {}} readOnly language="JavaScript" height="min(28rem, 60vh)" />
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
