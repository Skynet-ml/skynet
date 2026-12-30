"use client";

import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";

import { cn } from "@/shared/lib/utils";
import type { ActivityKind } from "@/shared/lib/activity-summary";
import { isTodoTool } from "@/shared/lib/todo-tools";

import { ChatFindContext, holdsQuery } from "./chat-find";
import { MessageMarkdown, RawText } from "./lazy-message-markdown";
import { RevealText } from "./reveal-text";
import { ThinkingSection } from "./thinking-section";
import {
  TurnActivity,
  withoutRepeatedReply,
  type EarlierTurn,
  type TurnThinking,
} from "./turn-activity";
import { turnStart, visibleThinking } from "./turn-timing";
import type { AgentMessage, AgentThinking, AgentToolCall } from "./types";

interface AgentBubbleProps {
  msg: AgentMessage;
  /**
   * Earlier replies of the same work block, oldest first. With a turn
   * history they show inside it, before ``msg``, under one header.
   */
  earlier?: readonly AgentMessage[];
  /** Places in ``earlier`` of the replies whose text stays on view when the history folds. */
  kept?: readonly number[];
  thinking?: AgentThinking;
  /** This turn is still running; defaults to the live thinking's flag. */
  streaming?: boolean;
  renderToolCall?: (call: AgentToolCall, ctx: { isRetry: boolean }) => React.ReactNode;
  /**
   * Calls that render as plain one-line steps in the turn's history; every
   * other call keeps its rich card there.
   */
  isStepCall?: (call: AgentToolCall) => boolean;
  /** What kind of step a call is, for the summary line over the turn's steps. */
  stepKind?: (call: AgentToolCall) => ActivityKind;
  /** The running step's line for its group's header, as Codex shows "Running npm test". */
  stepLabel?: (call: AgentToolCall) => string | null;
  /** Which links in the answer stay links; the rest render as plain text. */
  allowLink?: (href: string) => boolean;
  toolCallsBeforeContent?: boolean;
  /** Keeps the to-do list's calls as rows: a subagent's list shows nowhere else. */
  showTodoCalls?: boolean;
  /**
   * Shown after the turn's text: the coding tool finishes after the reply was
   * written, so its closing outcome comes last, as in Codex.
   */
  afterContent?: React.ReactNode;
  /** Shown before the answer while the turn runs too, such as a local CLI's notices. */
  beforeAnswer?: React.ReactNode;
  className?: string;
}

type VisibleCall = { call: AgentToolCall; isRetry: boolean; index: number };

/**
 * A turn's calls minus to-do list updates (unless `showTodo`), failures a later retry replaced and
 * the own calls of a subagent or a script, which show inside its row. Each is flagged if it is a retry.
 */
function visibleCalls(
  calls: readonly AgentToolCall[] | undefined,
  showTodo: boolean,
): VisibleCall[] {
  if (!calls?.length) return [];
  const ids = new Set(calls.map((c) => c.id));
  const result: VisibleCall[] = [];
  for (let i = 0; i < calls.length; i++) {
    const call = calls[i];
    if (!call || (!showTodo && isTodoTool(call.tool))) continue;
    const parent = call.payload?.parentId;
    if (typeof parent === "string" && parent !== call.id && ids.has(parent)) continue;
    // A failed script stays: the calls inside it may have changed something.
    if (call.status === "error" && call.payload?.kind !== "code") {
      const superseded = calls
        .slice(i + 1)
        .some(
          (later) =>
            later.tool === call.tool && (later.status === "done" || later.status === "running"),
        );
      if (superseded) continue;
    }
    const isRetry = calls
      .slice(0, i)
      .some((prior) => prior.tool === call.tool && prior.status === "error");
    result.push({ call, isRetry, index: i });
  }
  return result;
}

export function AgentBubble({
  msg,
  earlier,
  kept,
  thinking: liveThinking,
  streaming,
  renderToolCall,
  isStepCall,
  stepKind,
  stepLabel,
  allowLink,
  toolCallsBeforeContent = false,
  showTodoCalls = false,
  afterContent,
  beforeAnswer,
  className,
}: AgentBubbleProps) {
  const reduce = useReducedMotion();
  const query = React.useContext(ChatFindContext);
  const visibleToolCalls = React.useMemo(
    () => visibleCalls(msg.toolCalls, showTodoCalls),
    [msg.toolCalls, showTodoCalls],
  );

  const turnStreaming = streaming ?? Boolean(liveThinking?.streaming);
  // Segments saved on the message win: they stream live and outlast the
  // turn. Chats that only keep one live thinking state show it as one row.
  const allThinking = React.useMemo<readonly TurnThinking[]>(
    () =>
      withoutRepeatedReply(
        msg.thinkingSegments
          ? msg.thinkingSegments.map((s) => ({ ...s, streaming: turnStreaming }))
          : liveThinking
            ? [{ ...liveThinking, toolsBefore: 0 }]
            : [],
        msg.content,
      ),
    [msg.thinkingSegments, liveThinking, turnStreaming, msg.content],
  );
  // A segment with no reasoning yet is no row: it showed as "Thinking" for a
  // second and then vanished with the turn's header.
  const thinking = React.useMemo(() => visibleThinking(allThinking), [allThinking]);

  const stepCalls =
    renderToolCall && isStepCall ? visibleToolCalls.filter(({ call }) => isStepCall(call)) : [];
  const cardCalls = stepCalls.length
    ? visibleToolCalls.filter(({ call }) => !isStepCall?.(call))
    : visibleToolCalls;
  const hasTools = cardCalls.length > 0 && Boolean(renderToolCall);
  // A plan-mode turn with no other text replies with its plan, which already shows as the plan card.
  const repeatsPlan = msg.proposedPlan === true && msg.content.trim() === msg.plan?.trim();
  const hasText = !repeatsPlan && msg.content.trim().length > 0;
  const hasThinking = thinking.length > 0;
  const withHistory = Boolean(renderToolCall && isStepCall);
  // With a history, a card call (the coding tool) is activity too; without
  // it, a turn whose only call is that card had no header, and the header
  // vanished once its reasoning-less thinking row dropped out.
  const hasActivity =
    hasThinking || (withHistory ? visibleToolCalls.length > 0 : stepCalls.length > 0);

  // A proposed plan shows as its own card after the turn (afterContent), as in T3 Code.
  const plan = msg.proposedPlan ? undefined : msg.plan?.trim();
  const renderAnswer = (content: string, live = false) => (
    <div className="text-(length:--chat-font-size,0.875rem) leading-relaxed text-foreground">
      <React.Suspense fallback={<RawText text={content} />}>
        <MessageMarkdown
          content={content}
          allowLink={allowLink}
          streaming={live}
          uiBlocks
          visualizations
          toolNames
        />
      </React.Suspense>
    </div>
  );
  const answer = hasText && renderAnswer(msg.content, turnStreaming);

  // With a turn history, the plan and every call (cards too) sit in it in
  // the order they ran, and the answer comes last, as in Codex. ReActV2
  // takes back prose written before a tool (message_reset), so the
  // message's text is the turn's final answer.
  if (withHistory && renderToolCall) {
    const earlierTurns: EarlierTurn[] = (earlier ?? []).map((m, i) => ({
      thinking: withoutRepeatedReply(
        (m.thinkingSegments ?? []).map((s) => ({ ...s, streaming: false })),
        m.content,
      ),
      steps: visibleCalls(m.toolCalls, showTodoCalls).map((v) => ({
        ...v,
        card: !isStepCall?.(v.call),
      })),
      plan: m.plan?.trim() || undefined,
      narration: m.narration,
      answer: m.content.trim() ? renderAnswer(m.content) : null,
      text: m.content,
      keepAnswer: kept?.includes(i),
      durationMs: m.stats?.durationMs,
    }));
    const hasTurn =
      turnStreaming ||
      hasActivity ||
      Boolean(plan) ||
      Boolean(msg.narration?.length) ||
      earlierTurns.length > 0;
    if (!hasTurn && !hasText && !afterContent && !beforeAnswer) return null;
    return (
      // Codex's 16px item gap between the turn's activity and its answer.
      <div className={cn("flex w-full min-w-0 flex-col gap-4", className)}>
        {(hasTurn || hasText) && (
          <TurnActivity
            thinking={allThinking}
            steps={visibleToolCalls.map((v) => ({
              ...v,
              card: !isStepCall?.(v.call),
            }))}
            streaming={turnStreaming}
            answering={hasText}
            plan={plan}
            narration={msg.narration}
            renderStep={renderToolCall}
            renderNarration={renderAnswer}
            stepKind={stepKind}
            stepLabel={stepLabel}
            durationMs={msg.stats?.durationMs}
            startedAt={turnStart(allThinking, [])}
            earlier={earlierTurns}
          />
        )}
        {beforeAnswer}
        {answer}
        {afterContent}
      </div>
    );
  }

  if (!hasTools && !hasText && !hasActivity && !plan && !beforeAnswer) return null;
  const toolCalls = hasTools && renderToolCall && (
    <div className="flex flex-col gap-1.5">
      {cardCalls.map(({ call, isRetry }) => (
        <React.Fragment key={call.id}>{renderToolCall(call, { isRetry })}</React.Fragment>
      ))}
    </div>
  );

  // No bubble around the agent's side, as in Codex: the cards and the
  // answer sit straight on the panel at full width.
  return (
    <div className={cn("flex w-full min-w-0 flex-col gap-3", className)}>
      <AnimatePresence initial={false}>
        {plan && (
          <motion.div
            key="plan"
            initial={reduce ? false : { height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            transition={{ duration: 0.25, ease: [0.2, 0.8, 0.2, 1] }}
            className="overflow-hidden"
          >
            <RevealText
              text={plan}
              animate={false}
              className="block text-(length:--chat-font-size,0.875rem) leading-relaxed text-foreground/80"
            />
          </motion.div>
        )}
      </AnimatePresence>
      {thinking.map((t, i) => (
        <ThinkingSection
          key={i}
          thinking={t}
          compact
          // The section keeps its own state, except while the find bar's text is in it.
          {...(holdsQuery(query, t.reasoning) && { open: true, onOpenChange: () => {} })}
        />
      ))}
      {toolCallsBeforeContent && toolCalls}
      {beforeAnswer}
      {answer}
      {!toolCallsBeforeContent && toolCalls}
      {afterContent}
    </div>
  );
}
