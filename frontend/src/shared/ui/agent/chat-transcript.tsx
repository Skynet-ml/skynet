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
import { TtftIndicator } from "./ttft-indicator";
import { UserBubble, UserBubbleEditor } from "./user-bubble";
import { AnsweredQuestion } from "./answered-question";
import { NO_PARTS, asMessage, changed, type Message, type ModelParts } from "./model-parts";
import { moveTags } from "./model-tags";
import type {
  AgentMessage,
  AgentThinking,
  AgentToolCall,
  AnsweredItem,
  ChatCompaction,
  ModelTag,
} from "./types";

type Pair = TranscriptPair<AgentMessage>;

interface EditDraft {
  text: string;
  tags: readonly ModelTag[];
  /** The places in the text that the user did not write. */
  parts: ModelParts;
}

const NO_EDIT: EditDraft = { text: "", tags: [], parts: NO_PARTS };

interface ChatTranscriptState {
  isEditingAny: boolean;
  editingIndex: number | null;
}

interface ChatTranscriptProps {
  messages: readonly AgentMessage[];
  streaming: boolean;
  /** Returns false when the edit was refused; the editor then stays open. */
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
  trailing?: (state: ChatTranscriptState) => React.ReactNode;
  /** Told when an edit of an earlier message opens or closes, for UI outside the transcript. */
  onEditingChange?: (editing: boolean) => void;
  /** The editor of the message at `index`, in its place; `close` ends the edit. Without it, a text-only editor. */
  renderEditor?: (index: number, close: () => void) => React.ReactNode;
  /** Start a new chat from the message at `index`; no fork button without it. */
  onFork?: (index: number) => void;
  /** False hides the edit button of every user message, as T3 does for a CLI with no rollback. */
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
}

// The server and the hydrating client both see a time of 0, so no
// separator depends on a clock; the client's real time follows at once.
const serverNow = () => 0;

// Owns the "messages → user/agent pairs → bubbles + edit-and-resend wiring"
// glue that was duplicated between the generalist and code-agent panels.
// The trailing slot keeps panel-specific UI (approval cards, breadcrumb,
// error rows) composable and aware of the editing state for gating.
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
  onEditingChange,
  renderEditor,
  onFork,
  editable = true,
  renderCompaction,
  compacting,
  renderBeforeUser,
  answeredQuestion,
}: ChatTranscriptProps) {
  const [editingIndex, setEditingIndex] = React.useState<number | null>(null);
  const [editDraft, setEditDraft] = React.useState(NO_EDIT);
  const isEditingAny = editingIndex !== null;

  React.useEffect(() => {
    if (!isEditingAny || !onEditingChange) return;
    onEditingChange(true);
    return () => onEditingChange(false);
  }, [isEditingAny, onEditingChange]);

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

  // Reset editing state if the message we were editing falls off the array
  // (e.g. agent reset). Without this, a stale editingIndex would gate the
  // pair filter against a no-longer-existing index.
  React.useEffect(() => {
    if (editingIndex === null) return;
    if (editingIndex >= messages.length || messages[editingIndex]?.role !== "user") {
      setEditingIndex(null);
      setEditDraft(NO_EDIT);
    }
  }, [editingIndex, messages]);

  const startEdit = React.useCallback(({ index, msg }: NonNullable<Pair["user"]>) => {
    setEditingIndex(index);
    setEditDraft({ text: msg.content, tags: msg.modelTags ?? [], parts: msg.modelParts ?? NO_PARTS });
  }, []);

  const cancelEdit = React.useCallback(() => {
    setEditingIndex(null);
    setEditDraft(NO_EDIT);
  }, []);

  const submitEdit = React.useCallback(() => {
    if (editingIndex === null) return;
    const { text, tags, parts } = editDraft;
    if (!text.trim()) return;
    const content = changed(asMessage({ text, modelParts: parts }), (whole) => whole.trim());
    const sent = moveTags(text, tags, (whole) => whole.trim());
    if (editAndResend(editingIndex, content, sent) === false) return;
    setEditingIndex(null);
    setEditDraft(NO_EDIT);
  }, [editingIndex, editDraft, editAndResend]);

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
    const isEditing = pair.user !== null && editingIndex === pair.user.index;
    const agentMsg = pair.agent;
    const agentText = agentMsg?.content.trim() ?? "";
    const isStreamingThisPair = streaming && pair.key === latestAgentKey;
    const showActions =
      !isEditing &&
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

    const answered = pair.user && !isEditing ? answeredQuestion?.(pair.user.index) : null;
    const separatorAt = separators.get(pair.key) ?? null;
    return (
      <>
        {separatorAt !== null && <TimestampSeparator at={separatorAt} now={now} />}
        {rows("before")}
        {pair.user && renderBeforeUser?.(pair.user.index)}
        {pair.user &&
          (isEditing && renderEditor ? (
            renderEditor(pair.user.index, cancelEdit)
          ) : isEditing ? (
            <UserBubbleEditor
              value={editDraft.text}
              tags={editDraft.tags}
              parts={editDraft.parts}
              onChange={(text, tags, parts) => setEditDraft({ text, tags, parts })}
              onSubmit={submitEdit}
              onCancel={cancelEdit}
              disabled={streaming}
            />
          ) : answered ? (
            <AnsweredQuestion
              answers={answered.answers}
              note={answered.note}
              modelTags={pair.user.msg.modelTags}
              declined={answered.declined}
              text={pair.user.msg.content}
              editable={editable && !streaming}
              onEdit={() => pair.user && startEdit(pair.user)}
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
              editable={editable && !streaming}
              onEdit={() => pair.user && startEdit(pair.user)}
              onFork={onFork && (() => pair.user && onFork(pair.user.index))}
            />
          ))}
        {rows("afterUser")}
        {compactingHere}

        {agentMsg && !isEditing && (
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

  const visiblePairs = pairs.filter((pair) => {
    if (!isEditingAny || editingIndex === null) return true;
    if (pair.user === null) return true;
    return pair.user.index <= editingIndex;
  });

  const pairsNode = animatePairs ? (
    <AnimatePresence initial={false}>
      {visiblePairs.map((pair) => (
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
    visiblePairs.map((pair) => (
      <div key={pair.key} data-user-message={pair.user?.index} className="space-y-3">
        {renderPairBody(pair)}
      </div>
    ))
  );

  return (
    <>
      {pairsNode}
      {trailing?.({ isEditingAny, editingIndex })}
    </>
  );
}
