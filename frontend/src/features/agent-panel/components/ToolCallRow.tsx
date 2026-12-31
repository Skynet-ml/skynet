"use client";

import * as React from "react";
import type { Icon } from "@/shared/ui/icons";
import { formatMsg, msg } from "@/shared/lib/messages";
import { CopyButton } from "@/shared/ui/copy-button";
import { looksLikeMarkdown } from "@/shared/lib/markdown-hint";

import { useMcpPicture } from "@/features/local-engine";
import { StepRow } from "@/shared/ui/agent/activity-steps";
import {
  backgroundOf,
  startFailureLabel,
  subagentEnd,
  waitsForMemory,
  type BackgroundWork,
} from "@/shared/lib/subagent-transcript";
import { BackgroundStateLabel } from "@/shared/ui/agent/background-state";
import { ChatImages } from "@/shared/ui/agent/chat-images";
import { MediaUrlContext } from "@/shared/ui/agent/media-attachments";
import type { AgentToolCall } from "@/shared/ui/agent/types";
import {
  hasSubagentModel,
  SubagentDefaultsContext,
  SubagentModelChip,
  subagentModel,
} from "@/shared/ui/agent/subagent-model";

import { recipientName, subagentReport, waitedAgents } from "../lib/agent-results";
import { resolveChatMediaUrl, toolCallImages } from "../lib/chat-media";
import { commandAccess } from "../lib/command-access";
import { isBlank, isPlainObject } from "../lib/entry-format";
import { nativeToolView, parseJsonText, parseTagText, resultText } from "../lib/native-tool-view";
import { getCallLabel, getToolMeta, imageCreationState, isImageGeneration, kindIcon } from "../lib/tool-meta";
import { diffStat, elapsedParts } from "../lib/tool-row-stats";

// The backend's sandbox shell tool (attachment_sandbox.EXEC_COMMAND_TOOL).
const EXEC_COMMAND_TOOL = "exec_command";

import {
  MessageBody,
  messageStatus,
  SubagentActions,
  SubagentBody,
  SubagentItemsContext,
  WaitedAgentsBody,
} from "./AgentToolBody";
import { FileChangesList, fileChangesOf } from "./CliTurnParts";
import { CommandAccess } from "./CommandAccess";
import { CommandBox, parseExecResult } from "./CommandBox";
import { FoldedRows } from "./EntryRow";
import { McpHeader, nativeToolCard } from "./NativeToolBody";
import { OutputBox } from "./OutputBox";
import { Section, ToolProse } from "./ToolProse";

// A line's text up to this length counts as shown in full: the open row wraps
// it. Longer text, and a value that the host cut, shows in the details.
const LINE_TEXT_MAX = 300;
// The arguments a line can be made from, in the order the Claude host tries
// them (`_row_title` in claude.py); `name` is for Skynet's own summaries.
const LINE_FIELDS = [
  "description",
  "command",
  "file_path",
  "notebook_path",
  "path",
  "pattern",
  "query",
  "url",
  "skill",
  "name",
];

interface ToolCallRowProps {
  call: AgentToolCall;
  /** One-liner (verb and target) that replaces ``call.reason`` in the collapsed line. */
  summary?: string | null;
  /** Override for the line's title. Defaults to the tool's verb, else ``TOOL_META.title``. */
  title?: string | null;
  /** Override for the line's icon. Defaults to ``TOOL_META.icon``. */
  icon?: Icon;
  /**
   * Replaces the default args/result body, e.g. a result table. Shown in the
   * same indented area so every tool opens the same way.
   */
  customBody?: React.ReactNode;
  /** The call waits for the user's approval: the line reads "Awaiting approval" and shimmers. */
  awaitingApproval?: boolean;
  /** A local CLI subagent's own calls, shown before its args and result. */
  nested?: React.ReactNode;
  /** A subagent's own calls; their presence marks the row as a subagent. */
  subagentCalls?: readonly AgentToolCall[];
  /** The background shell that this call started, as the Background tab lists it. */
  shell?: Pick<BackgroundWork, "state" | "reason" | "exitCode" | "output">;
  /** Stops a running subagent; the open row shows the action. Pass it only while a stop can work. */
  onStop?: () => void;
  /** Opens the subagent's own chat in the Subagents tab; the open row shows the action. */
  onOpen?: () => void;
}

/**
 * One tool invocation as a quiet one-line step, as in Codex: the tool's icon
 * and title in muted text, the per-tool summary after it, the running step
 * shimmering and a failed one marked with a warning. Clicking opens the args
 * and result as plain indented text, no frame.
 */
export function ToolCallRow({
  call,
  summary,
  title,
  icon,
  customBody,
  awaitingApproval = false,
  nested,
  subagentCalls,
  shell,
  onStop,
  onOpen,
}: ToolCallRowProps) {
  const meta = getToolMeta(call.tool);
  const derivedTitle = title ?? getCallLabel(call, awaitingApproval);

  const payload = (call.payload ?? {}) as Record<string, unknown>;
  const args = isPlainObject(payload.arguments) ? payload.arguments : {};
  const images = React.useMemo(() => toolCallImages(payload.media), [payload.media]);
  const result = payload.result;
  // A made image is the answer itself, so it shows below the line without a click.
  const madeImage = isImageGeneration(call);
  const showCreation = madeImage && !awaitingApproval && !call.userDeclined && !call.autoReviewDenied;
  const argEntries = Object.entries(args);
  const hasArgs = argEntries.some(([, v]) => !isBlank(v));
  const hasResult = result !== undefined && result !== null && result !== "";
  // SKY-1006: a running command's output, replaced by the result at tool_end.
  // A dropped stream marks the call failed with no result; keep what the user watched.
  const liveOutput =
    (call.status === "running" || call.status === "error") &&
    !hasResult &&
    typeof payload.liveOutput === "string"
      ? payload.liveOutput
      : "";

  const isError = call.status === "error";

  // A shell command opens to the Codex shell box, not to its args and result.
  // A local CLI's command item names its command and gives its exit code apart.
  const cliCommand = payload.kind === "command";
  const rawCommand =
    call.tool === EXEC_COMMAND_TOOL ? args.cmd : cliCommand ? (args.command ?? args.cmd) : undefined;
  const command = typeof rawCommand === "string" ? rawCommand.trim() : "";
  const cliExitCode = typeof payload.exitCode === "number" ? payload.exitCode : null;
  const exec =
    typeof result === "string"
      ? cliCommand
        ? { output: result, exitCode: cliExitCode }
        : parseExecResult(result)
      : null;
  const { unsandboxed, hosts } = commandAccess(call.tool === EXEC_COMMAND_TOOL ? args : undefined);
  const commandProps = command && (!hasResult || exec) && {
    command,
    access: unsandboxed || hosts ? <CommandAccess args={args} /> : null,
    // The call's own result tells only how a background command started.
    output: shell ? (shell.output ?? "") : exec?.output || liveOutput || (backgroundOf(call).output ?? ""),
    exitCode: shell ? shell.exitCode : (exec?.exitCode ?? cliExitCode),
    isError: isError || shell?.state === "failed",
  };
  // A local CLI's file-change item opens to each file's diff.
  const changes = fileChangesOf(payload);
  const stat = diffStat(changes);
  const isSubagent = payload.kind === "subagent" || subagentCalls !== undefined;
  // A background subagent's call ends at once; its time would read "0s" while it works on.
  const background = payload.background === true;
  const followUp = isSubagent && Boolean(args.helper);
  const own = isSubagent ? { ...backgroundOf(call), state: subagentEnd(call).status } : backgroundOf(call);
  // The shell list knows more than the call: a later read or stop can tell the end of an old chat's shell.
  const lostAgent = isSubagent && own.state === "lost";
  const work = shell ?? (background || lostAgent || (isSubagent && own.state === "stopped") ? own : null);
  // A command counts only while it runs: a finished one says enough with its exit status.
  const runningCommand = Boolean(command) && call.status === "running";
  const elapsed = useElapsedMs((isSubagent && !background && !lostAgent) || runningCommand ? call : null);
  // A background subagent's call is done while it works on, so the owner of `onStop` decides.
  const canStop = isSubagent && Boolean(onStop);
  const canOpen = isSubagent && Boolean(onOpen);
  const waiting = isSubagent && waitsForMemory(call);
  // A CLI's own tool (a read, an edit, a search, a to-do list) opens to its own card.
  const view =
    customBody === undefined && !commandProps && !changes.length
      ? // A failed call's result is its error, not a report, an answer or a list.
        nativeToolView(call.tool, payload.kind, args, isError ? undefined : result, call.reason)
      : null;
  // Codex and the ACP CLIs name a call `server.tool`, so its server is not apart.
  const picture = useMcpPicture(view?.type === "mcp" ? view.server || (/^([\w-]+)\.[\w-]+$/.exec(call.tool)?.[1] ?? "") : "");
  const subagents = React.useContext(SubagentItemsContext);
  const waited = view?.type === "agents" ? waitedAgents(view.reports, call, subagents) : [];
  // A wait that no agent of the chat explains shows its own arguments and result. While it
  // runs, or when it failed, an agent that is only an id explains nothing.
  const explained =
    call.status === "done" ? waited.length > 0 : waited.some((agent) => agent.name || agent.state || agent.report);
  const lost =
    call.status === "done" &&
    view?.type === "agents" &&
    !view.note &&
    view.reports.every((r) => !r.state && !r.text && !r.rest);
  const nativeView = view && view.type !== "mcp" && (view.type !== "agents" || explained) ? view : null;
  const task = nativeView?.type === "subagent" ? nativeView.prompt || nativeView.description : "";
  // The arguments of a subagent call that names no task show as they are.
  const namelessTask = nativeView?.type === "subagent" && !task;
  // The host gives no detail for these calls, so the line names whom or what they are about.
  const viewDetail =
    nativeView?.type === "agents"
      ? waited.flatMap((agent) => agent.name || []).join(", ")
      : nativeView?.type === "message"
        ? recipientName(nativeView.to, subagents)
        : nativeView?.type === "questions"
          ? nativeView.items[0]?.question
          : "";
  // A tagged model that got no subagent has no work to name, so the line says why.
  const startFailure = startFailureLabel(call);
  const triggerText = startFailure
    ? msg(startFailure)
    : (summary ?? (call.reason || viewDetail || null));
  const showReasonInBody = call.reason && call.reason !== triggerText;
  // The one rule for every kind of row: the details leave out what the line shows in full.
  const lineText =
    triggerText && triggerText.length <= LINE_TEXT_MAX && !triggerText.trim().includes("\n") ? triggerText.trim() : "";
  const inRow = (text: string) => lineText !== "" && text.trim() === lineText;
  // A file change's line can hold a verb before its path ("Edit src/a.ts").
  const [change] = changes.length === 1 ? changes : [];
  const pathShown =
    change !== undefined && !change.oldPath && (inRow(change.path) || lineText.endsWith(` ${change.path}`));
  const changesShown =
    customBody === undefined &&
    changes.length > 0 &&
    !(pathShown && change?.change === "modify" && !change.diff.trim());
  // While the live box shows below the line, the open row adds nothing.
  const commandShown = inRow(command);
  let commandBody: React.ReactNode;
  if (customBody === undefined && commandProps) {
    const nothingNew =
      commandShown && !commandProps.access && !commandProps.output && commandProps.exitCode === null;
    commandBody =
      liveOutput || nothingNew ? null : <CommandBox {...commandProps} commandShown={commandShown} />;
  }
  // Only the argument that made the line is left out; another one can have the same value.
  const lineField = LINE_FIELDS.find((key) => typeof args[key] === "string" && inRow(args[key]));
  const shownArgs = argEntries.filter(([key]) => key !== lineField);
  const showArgs =
    customBody === undefined &&
    commandBody === undefined &&
    shownArgs.some(([, v]) => !isBlank(v)) &&
    (!nativeView || namelessTask) &&
    !changes.length;
  const showMcpHeader =
    view?.type === "mcp" &&
    (hasArgs || hasResult || call.status === "running") &&
    !inRow(view.server ? `${view.server}: ${view.tool}` : view.tool) &&
    !inRow(`${view.server}.${view.tool}`);
  const showRunningHint = !madeImage && !hasArgs && !hasResult && !liveOutput && !nativeView && call.status === "running";
  // A subagent's report is text; a host that answers with data shows as rows instead.
  const dataReport = nativeView?.type === "subagent" && hasResult && !resultText(result).trim();
  // A card shows its result itself; only a failure or such data shows apart.
  const showResult = hasResult && (!nativeView || isError || dataReport);
  const [agent] = waited.length === 1 ? waited : [];
  const agentShown = agent !== undefined && inRow(agent.name);
  let card: React.ReactNode = null;
  if (nativeView?.type === "subagent") {
    if (hasArgs || hasResult || call.status === "running" || subagentReport(call) !== "")
      card = (
        <SubagentBody
          call={call}
          task={inRow(task) ? "" : task}
          nested={nested}
          showReport={!isError && !dataReport}
        />
      );
  } else if (nativeView?.type === "agents") {
    if (!agentShown || agent.state || agent.report || agent.rest || nativeView.note || lost)
      card = <WaitedAgentsBody agents={waited} note={nativeView.note} lost={lost} nameShown={agentShown} />;
  } else if (nativeView?.type === "message") {
    const to = recipientName(nativeView.to, subagents);
    const toShown = inRow(to);
    const text = !toShown && inRow(nativeView.text) ? "" : nativeView.text;
    const status = messageStatus(nativeView);
    if ((to && !toShown) || text.trim() || status)
      card = <MessageBody to={toShown ? "" : to} text={text} status={status} failed={nativeView.failed} />;
  } else if (nativeView) {
    card = nativeToolCard({ view: nativeView, status: call.status, inRow });
  }
  // Text that the line cannot hold shows whole in the details, unless they already hold it.
  const longText = lineText ? "" : (summary ?? call.reason ?? "").trim();
  const held = [
    commandBody === undefined ? "" : command,
    changesShown ? `Edit ${changes.map((c) => c.path).join(", ")}` : "",
    ...(nativeView?.type === "subagent" ? [task] : Object.values(nativeView ?? {})),
    ...(nativeView?.type === "questions" ? nativeView.items.map((item) => item.question) : []),
    ...(showArgs ? Object.values(args) : []),
  ];
  const showLongText =
    longText !== "" && !held.some((v) => typeof v === "string" && v.trim().startsWith(longText));
  const hasBody =
    customBody !== undefined ||
    Boolean(nested) ||
    canStop ||
    canOpen ||
    changesShown ||
    showReasonInBody ||
    showLongText ||
    (images.length > 0 && !madeImage) ||
    (commandBody !== undefined
      ? commandBody !== null
      : showMcpHeader || showArgs || card !== null || showResult || showRunningHint);

  return (
    <StepRow
      icon={icon ?? kindIcon(payload.kind, call.tool) ?? meta.icon}
      picture={picture}
      label={derivedTitle}
      detail={
        triggerText && (
          <span dir="auto" title={triggerText}>
            {triggerText}
          </span>
        )
      }
      wrapDetail={lineText}
      // Codex shows a call the user declined as a plain step, not as a failure. A lost subagent's mark says its end.
      status={
        call.userDeclined || lostAgent
          ? "done"
          : awaitingApproval && !call.autoReviewDenied
            ? "running"
            : call.status
      }
      errorLabel={msg("auto.features.agent.panel.components.toolcallrow.literal.7")}
      marks={
        <>
          {isSubagent && <SubagentModelMark callId={call.id} args={args} />}
          {stat && <DiffStat {...stat} />}
          {elapsed !== null && (
            <span className="shrink-0 tabular-nums opacity-70">{formatElapsed(elapsed)}</span>
          )}
          {followUp && <span className="shrink-0 opacity-70">{msg("agent.subagent.follow_up")}</span>}
          {/* A failed launch started no work, and the line already says that it failed. */}
          {waiting && (
            <span data-state-label="waiting" className="shrink-0 opacity-70">
              {msg("agent.subagent.waiting_memory")}
            </span>
          )}
          {work && !waiting && (!isError || lostAgent) && (
            <span className="inline-flex shrink-0 items-center gap-1.5 opacity-70">
              {work.state === "running" ? (
                <span data-state-label="running">{msg("agent.subagent.background")}</span>
              ) : (
                <BackgroundStateLabel state={work.state} reason={work.reason} />
              )}
            </span>
          )}
          {payload.stopped === true && !isSubagent && !work && (
            <span className="shrink-0 opacity-70">{msg("agent.subagents.status.stopped")}</span>
          )}
        </>
      }
      // The row starts closed, so the live text shows below its line, as the Codex running cell does.
      below={
        liveOutput
          ? (line) => (
              <div className="pb-2 pe-1 ps-5.5 pt-0.5">
                {commandProps ? (
                  <LiveCommand {...commandProps} inRow={commandShown} {...line} />
                ) : (
                  <Section label={msg("agent.tool.live_output")}>
                    <OutputBox text={liveOutput} testId="tool-live-output" />
                  </Section>
                )}
              </div>
            )
          : showCreation
            ? () => (
                <div className="pb-2 pe-1 ps-5.5 pt-0.5">
                  <CallImages call={call} images={images} result={result} made />
                </div>
              )
            : undefined
      }
    >
      {hasBody && (
        <>
          {showLongText && (
            <div dir="auto" className="whitespace-pre-wrap wrap-anywhere">
              {longText}
            </div>
          )}
          {showReasonInBody && <div>{call.reason}</div>}
          {nested && nativeView?.type !== "subagent" && <div className="flex flex-col gap-0.5">{nested}</div>}
          {changesShown && <FileChangesList changes={changes} pathShown={pathShown} />}
          {customBody !== undefined || commandBody !== undefined ? (
            (customBody ?? commandBody)
          ) : (
            <>
              {showMcpHeader && <McpHeader server={view.server} tool={view.tool} />}
              {showArgs && (
                <Section label={msg("auto.features.agent.panel.components.toolcallrow.literal.3")}>
                  <dl className="space-y-1.5">
                    <FoldedRows entries={shownArgs} />
                  </dl>
                </Section>
              )}
              {card}
              {showResult && (
                <Section
                  label={
                    isError
                      ? msg("auto.features.agent.panel.components.toolcallrow.literal.4")
                      : msg("auto.features.agent.panel.components.toolcallrow.literal.5")
                  }
                >
                  <ResultBody result={result} isError={isError} />
                </Section>
              )}
              {showRunningHint && (
                <div className="italic">
                  {msg("auto.features.agent.panel.components.toolcallrow.2")}
                </div>
              )}
            </>
          )}
          {!madeImage && images.length > 0 && <CallImages call={call} images={images} result={result} />}
          {(canOpen || canStop) && (
            <SubagentActions
              title={derivedTitle}
              onStop={canStop ? onStop : undefined}
              onOpen={canOpen ? onOpen : undefined}
            />
          )}
        </>
      )}
    </StepRow>
  );
}

/** A call's images. While an agent makes one, its frame shows the wait; then the image, or why there is none. */
function CallImages({
  call,
  images,
  result,
  made = false,
}: {
  call: AgentToolCall;
  images: React.ComponentProps<typeof ChatImages>["images"];
  result: unknown;
  made?: boolean;
}) {
  // The Subagents tab draws rows outside the transcript, which has the resolver.
  const resolve = React.useContext(MediaUrlContext) ?? resolveChatMediaUrl;
  const state = imageCreationState(call);
  return (
    <MediaUrlContext.Provider value={resolve}>
      <ChatImages
        images={images}
        creation={
          made
            ? {
                state,
                label: msg(
                  state === "creating"
                    ? "agent.tool.verb.image.running"
                    : state === "cancelled"
                      ? "agent.tool.image.cancelled"
                      : "agent.tool.image.failed",
                ),
              }
            : undefined
        }
        // The CLI returns the prompt it used, or the error.
        caption={made && typeof result === "string" ? result.trim() : undefined}
      />
    </MediaUrlContext.Provider>
  );
}

/**
 * A running command's box. It names the command only when the line above does not show it whole.
 * The line's first measured width decides, so a resize does not move the output while it streams.
 * A chat that is hidden has no width yet, so its box names the command.
 */
function LiveCommand({
  inRow,
  cut,
  open,
  ...box
}: Omit<React.ComponentProps<typeof CommandBox>, "commandShown"> & {
  inRow: boolean;
  cut: boolean | null;
  open: boolean;
}) {
  const [firstCut, setFirstCut] = React.useState(cut);
  if (firstCut === null && cut !== null) setFirstCut(cut);
  return <CommandBox {...box} commandShown={inRow && (open || firstCut === false)} />;
}

/** A subagent row's model chip: the call's own model, or else its turn's. */
function SubagentModelMark({ callId, args }: { callId: string; args: Record<string, unknown> }) {
  const fallback = React.useContext(SubagentDefaultsContext)?.(callId);
  const model = subagentModel(args);
  if (!hasSubagentModel(model, fallback)) return null;
  return (
    <span className="shrink-0 text-[0.6875rem]">
      <SubagentModelChip model={model} fallback={fallback} />
    </span>
  );
}

/** T3 Code's diff stat: "+N -N" in the added and removed colors, read out as words. */
function DiffStat({ additions, deletions }: { additions: number; deletions: number }) {
  return (
    <span
      role="group"
      aria-label={formatMsg("agent.tool.diff_stat", { additions, deletions })}
      className="inline-flex shrink-0 items-center gap-1 font-mono text-[0.6875rem] tabular-nums"
      dir="ltr"
    >
      <span aria-hidden="true" className="text-[var(--diff-added-text)]">
        +{additions}
      </span>
      <span aria-hidden="true" className="text-[var(--diff-removed-text)]">
        -{deletions}
      </span>
    </span>
  );
}

export function formatElapsed(ms: number): string {
  const p = elapsedParts(ms);
  if (p.unit === "s") return formatMsg("agent.elapsed.seconds", { seconds: p.seconds });
  if (p.unit === "m") return formatMsg("agent.elapsed.minutes", { minutes: p.minutes, seconds: p.seconds });
  return formatMsg("agent.elapsed.hours", { hours: p.hours, minutes: p.minutes });
}

/** A call's elapsed time, ticking each second while it runs; null for no call. */
export function useElapsedMs(call: AgentToolCall | null): number | null {
  const running = call?.status === "running";
  const [now, setNow] = React.useState(() => Date.now());
  React.useEffect(() => {
    if (!running) return;
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [running]);
  if (!call || !call.startedAt) return null;
  const end = running ? Math.max(now, call.startedAt) : (call.endedAt ?? null);
  return end === null ? null : end - call.startedAt;
}

export function ResultBody({ result, isError }: { result: unknown; isError: boolean }) {
  if (typeof result === "string") {
    const trimmed = result.trim();
    if (!trimmed) {
      return <EmptyPlaceholder />;
    }
    // An MCP tool's JSON text reads as a key/value table, not as raw JSON;
    // the copy button still gives the raw text.
    // Claude Code's task tools answer in tags, which read as the same table.
    const parsed = parseJsonText(trimmed) ?? parseTagText(trimmed);
    if (parsed) {
      return (
        <div className="group/output relative any-pointer-coarse:min-h-[44px]">
          <div className="pe-7 any-pointer-coarse:pe-[48px]">
            <ResultBody result={parsed} isError={isError} />
          </div>
          <CopyButton
            text={trimmed}
            ariaLabel={msg("auto.features.agent.panel.components.toolcallrow.literal.10")}
            copiedAriaLabel={msg("auto.features.agent.panel.components.toolcallrow.literal.9")}
            stopPropagation
            className="absolute end-0 top-0 opacity-0 transition-opacity focus-visible:opacity-100 group-hover/output:opacity-100 any-pointer-coarse:opacity-100 motion-reduce:transition-none"
          />
        </div>
      );
    }
    if (!isError && looksLikeMarkdown(trimmed)) {
      return <ToolProse text={trimmed} />;
    }
    return (
      <div className="group/output relative any-pointer-coarse:min-h-[44px]" dir="ltr">
        <OutputBox text={trimmed} isError={isError} testId="tool-result-output" className="pe-9 any-pointer-coarse:py-[13px] any-pointer-coarse:pe-[48px]" />
        <CopyButton
          text={trimmed}
          ariaLabel={msg("auto.features.agent.panel.components.toolcallrow.literal.10")}
          copiedAriaLabel={msg("auto.features.agent.panel.components.toolcallrow.literal.9")}
          stopPropagation
          className="absolute end-1.5 top-1.5 any-pointer-coarse:end-0 any-pointer-coarse:top-0 opacity-0 transition-opacity focus-visible:opacity-100 group-hover/output:opacity-100 any-pointer-coarse:opacity-100 motion-reduce:transition-none"
        />
      </div>
    );
  }

  if (isPlainObject(result)) {
    const entries = Object.entries(result);
    if (isBlank(result)) {
      return <EmptyPlaceholder />;
    }
    return (
      <dl className="space-y-1.5">
        <FoldedRows entries={entries} />
      </dl>
    );
  }

  if (Array.isArray(result)) {
    if (isBlank(result)) {
      return <EmptyPlaceholder />;
    }
    // MCP content parts ({type: "text", text}) read as their text.
    if (result.every((part) => isPlainObject(part) && part.type === "text" && typeof part.text === "string")) {
      return <ResultBody result={resultText(result)} isError={isError} />;
    }
    return (
      <dl className="space-y-1.5">
        <FoldedRows entries={result.map((item, idx) => [`${idx + 1}`, item] as [string, unknown])} />
      </dl>
    );
  }

  return (
    <div className="font-mono text-[0.6875rem]/[1.55] text-foreground/90" dir="ltr">
      {String(result)}
    </div>
  );
}

function EmptyPlaceholder() {
  return <div className="text-[0.6875rem]/[1.55] text-muted-foreground/60">—</div>;
}
