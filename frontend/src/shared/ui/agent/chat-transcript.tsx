"use client";

import * as React from "react";
import { AnimatePresence, motion } from "motion/react";

import type { ActivityKind } from "@/shared/lib/activity-summary";

import { AgentBubble } from "./agent-bubble";
import { compactionSlots, placeSlots, type SlotPlace } from "./compaction-slots";
import { MessageActions } from "./message-actions";
import { minuteClockNow, separatorTimes, subscribeMinuteClock } from "./message-time";
import { pairMessages, type Pair as TranscriptPair } from "./transcript-pairs";
import { TimestampSeparator } from "./timestamp-separator";
import { ToolNamesContext, type ToolNameLookup } from "./tool-names";
import { TtftIndicator } from "./ttft-indicator";
import { UserBubble } from "./user-bubble";
import { AnsweredQuestion } from "./answered-question";
import { asMessage, NO_PARTS, type Message } from "./model-parts";
import type {
  AgentMessage,
  AgentThinking,
  AgentToolCall,
  AnsweredItem,
  ChatCompaction,
  ModelTag,
} from "./types";

type Pair = TranscriptPair<AgentMessage>;

interface ChatTranscriptProps {
  messages: readonly AgentMessage[];
  streaming: boolean;
  editAndResend: (
    index: number,
    content: Message,
    modelTags?: readonly ModelTag[],
  ) => boolean | void;
  thinking?: AgentThinking;
  renderToolCall?: (call: AgentToolCall, ctx: { isRetry: boolean }) => React.ReactNode;
  isStepCall?: (call: AgentToolCall) => boolean;
  stepKind?: (call: AgentToolCall) => ActivityKind;
  /** The running step's line for its group's header, as Codex shows "Running npm test". */
  stepLabel?: (call: AgentToolCall) => string | null;
  toolCallsBeforeContent?: boolean;
  /** Keeps the to-do list's calls as rows: a subagent's list shows nowhere else. */
  showTodoCalls?: boolean;
  /** Which links in agent answers stay links; the rest render as plain text. */
  allowLink?: (href: string) => boolean;
  /** What an agent message shows after its text once its turn ends, such as the files it edited. */
  renderAfterContent?: (msg: AgentMessage) => React.ReactNode;
  /** What an agent message shows before its answer, while it streams too. */
  renderBeforeAnswer?: (msg: AgentMessage) => React.ReactNode;
  animatePairs?: boolean;
  trailing?: React.ReactNode;
  /** Put the message at `index` back in the composer; no rewind button without it. */
  onRewind?: (index: number) => void;
  /** Start a new chat from the message at `index`; no fork button without it. */
  onFork?: (index: number) => void;
  /** False hides Regenerate, as T3 does for a CLI with no rollback. */
  editable?: boolean;
  /** The row of a compaction, drawn where it ran: after its turn's user message, or after the chat's last message. */
  renderCompaction?: (entry: ChatCompaction) => React.ReactNode;
  /** The live row of a compaction that the streaming turn runs before its answer. */
  compacting?: React.ReactNode;
  /** A line drawn before a turn's user message, such as a model change; given the message's index. */
  renderBeforeUser?: (userIndex: number) => React.ReactNode;
  /** The questions a user message answers through the picker; that message then shows as the answered card. */
  answeredQuestion?: (
    userIndex: number,
  ) => { answers: AnsweredItem[]; note: string; declined?: boolean } | null;
  /** The tools that show with their icon and readable name where the agent's text names one. */
  toolNames?: ToolNameLookup;
}

// The server and the hydrating client both see a time of 0, so no
// separator depends on a clock; the client's real time follows at once.
const serverNow = () => 0;

// Owns the "messages → user/agent pairs → bubbles" glue that was duplicated
// between the generalist and code-agent panels. The trailing slot keeps
// panel-specific UI (approval cards, breadcrumb, error rows) composable.
export function ChatTranscript({
  messages,
  streaming,
  editAndResend,
  thinking,
  renderToolCall,
  isStepCall,
  stepKind,
  stepLabel,
  toolCallsBeforeContent,
  showTodoCalls,
  allowLink,
  renderAfterContent,
  renderBeforeAnswer,
  animatePairs,
  trailing,
  onRewind,
  onFork,
  editable = true,
  renderCompaction,
  compacting,
  renderBeforeUser,
  answeredQuestion,
  toolNames,
}: ChatTranscriptProps) {
  const pairs = React.useMemo(() => pairMessages(messages), [messages]);

  const compactionsByPair = React.useMemo(
    () =>
      placeSlots(
        compactionSlots(messages),
        pairs.map((pair) => ({
          key: pair.key,
          user: pair.user?.index ?? null,
          last: pair.agent ? messages.indexOf(pair.agent) : (pair.user?.index ?? -1),
        })),
      ),
    [pairs, messages],
  );

  const now = React.useSyncExternalStore(subscribeMinuteClock, minuteClockNow, serverNow);
  const separators = React.useMemo(() => {
    const times = separatorTimes(
      pairs.map((pair) => [
        ...(pair.user ? [{ role: "user" as const, at: pair.user.msg.createdAt }] : []),
        // Codex times a reply by the start of its final answer. Replies stored
        // before the backend sent that time fall back to when they ended.
        ...(pair.agent
          ? [{ role: "agent" as const, at: pair.agent.stats?.finalAnswerAt ?? pair.agent.createdAt }]
          : []),
      ]),
      now,
    );
    return new Map(pairs.map((pair, i) => [pair.key, times[i] ?? null]));
  }, [pairs, now]);

  const latestAgentKey = React.useMemo(() => {
    for (let i = pairs.length - 1; i >= 0; i--) {
      const p = pairs[i];
      if (p && p.agent) return p.key;
    }
    return null;
  }, [pairs]);

  const handleRegenerate = React.useCallback(
    (userIndex: number, userContent: string) => {
      if (streaming) return;
      editAndResend(
        userIndex,
        asMessage({ text: userContent, modelParts: messages[userIndex]?.modelParts ?? NO_PARTS }),
        messages[userIndex]?.modelTags,
      );
    },
    [streaming, editAndResend, messages],
  );

  const renderPairBody = (pair: Pair) => {
    const agentMsg = pair.agent;
    const agentText = agentMsg?.content.trim() ?? "";
    const isStreamingThisPair = streaming && pair.key === latestAgentKey;
    const showActions =
      agentMsg !== null &&
      !isStreamingThisPair &&
      (agentText.length > 0 || Boolean(agentMsg.model));

    // The send → first-token gap: mirrors exactly when AgentBubble collapses to
    // null (no text, tools, or reasoning yet). The ember stands in for that
    // empty placeholder and is unmounted the moment any of those signals lands.
    const pairThinking = pair.key === latestAgentKey ? thinking : undefined;
    const hasThinking = agentMsg?.thinkingSegments
      ? agentMsg.thinkingSegments.some(
          (s) => s.reasoning || (isStreamingThisPair && s.startedAt),
        )
      : Boolean(
          pairThinking &&
            (pairThinking.reasoning || (pairThinking.streaming && pairThinking.startedAt)),
        );
    // A turn with a history shows Codex's own "Thinking" line from the start.
    const compactingHere = isStreamingThisPair ? compacting : undefined;
    const isWaitingFirstToken =
      !compactingHere &&
      !(renderToolCall && isStepCall) &&
      isStreamingThisPair &&
      agentText.length === 0 &&
      !(agentMsg?.toolCalls?.length ?? 0) &&
      !hasThinking;

    const agentIndex = agentMsg ? messages.indexOf(agentMsg) : -1;
    const rows = (place: SlotPlace) =>
      renderCompaction &&
      compactionsByPair
        .get(pair.key)
        ?.filter((row) => row.place === place)
        .map(({ slot }) => (
          <React.Fragment key={slot.anchor}>{renderCompaction(slot.entry)}</React.Fragment>
        ));

    const answered = pair.user ? answeredQuestion?.(pair.user.index) : null;
    const separatorAt = separators.get(pair.key) ?? null;
    const rewind =
      onRewind && !streaming ? () => pair.user && onRewind(pair.user.index) : undefined;
    return (
      <>
        {separatorAt !== null && <TimestampSeparator at={separatorAt} now={now} />}
        {rows("before")}
        {pair.user && renderBeforeUser?.(pair.user.index)}
        {pair.user &&
          (answered ? (
            <AnsweredQuestion
              answers={answered.answers}
              note={answered.note}
              modelTags={pair.user.msg.modelTags}
              declined={answered.declined}
              text={pair.user.msg.content}
              onRewind={rewind}
              onFork={onFork && (() => pair.user && onFork(pair.user.index))}
              createdAt={pair.user.msg.createdAt}
            />
          ) : (
            <UserBubble
              content={pair.user.msg.content}
              createdAt={pair.user.msg.createdAt}
              media={pair.user.msg.media}
              modelTags={pair.user.msg.modelTags}
              scheduled={pair.user.msg.scheduled}
              onRewind={rewind}
              onFork={onFork && (() => pair.user && onFork(pair.user.index))}
            />
          ))}
        {rows("afterUser")}
        {compactingHere}

        {agentMsg && (
          <div className="flex">
            <div className="flex w-full min-w-0 flex-col items-start gap-1.5 pt-1">
              {isWaitingFirstToken && <TtftIndicator />}
              <AgentBubble
                msg={agentMsg}
                earlier={pair.earlier}
                thinking={pair.key === latestAgentKey ? thinking : undefined}
                streaming={isStreamingThisPair}
                renderToolCall={renderToolCall}
                isStepCall={isStepCall}
                stepKind={stepKind}
                stepLabel={stepLabel}
                toolCallsBeforeContent={toolCallsBeforeContent}
                showTodoCalls={showTodoCalls}
                allowLink={allowLink}
                afterContent={isStreamingThisPair ? undefined : renderAfterContent?.(agentMsg)}
                beforeAnswer={renderBeforeAnswer?.(agentMsg)}
                className="max-w-full"
              />
              {showActions && (
                <MessageActions
                  text={agentMsg.content}
                  model={agentMsg.model}
                  servedModel={agentMsg.servedModel}
                  stats={agentMsg.stats}
                  createdAt={agentMsg.createdAt}
                  // A CLI that cannot take back turns (T3's Muse) offers no regenerate.
                  // A schedule's turn has none: a new run would make its prompt the user's own message.
                  onRegenerate={
                    pair.user && !pair.user.msg.scheduled && editable
                      ? () =>
                          pair.user &&
                          handleRegenerate(pair.user.index, pair.user.msg.content)
                      : undefined
                  }
                  onFork={onFork && agentIndex >= 0 ? () => onFork(agentIndex) : undefined}
                />
              )}
            </div>
          </div>
        )}
        {rows("after")}
      </>
    );
  };

  const pairsNode = animatePairs ? (
    <AnimatePresence initial={false}>
      {pairs.map((pair) => (
        <motion.div
          key={pair.key}
          data-user-message={pair.user?.index}
          initial={{ opacity: 0, y: 4 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.18, ease: [0.2, 0.8, 0.2, 1] }}
          className="space-y-3"
        >
          {renderPairBody(pair)}
        </motion.div>
      ))}
    </AnimatePresence>
  ) : (
    pairs.map((pair) => (
      <div key={pair.key} data-user-message={pair.user?.index} className="space-y-3">
        {renderPairBody(pair)}
      </div>
    ))
  );

  return (
    <ToolNamesContext.Provider value={toolNames ?? null}>
      {pairsNode}
      {trailing}
    </ToolNamesContext.Provider>
  );
}
