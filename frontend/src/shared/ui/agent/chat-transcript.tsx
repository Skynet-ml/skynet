"use client";

import * as React from "react";
import { AnimatePresence, motion } from "motion/react";

import type { ActivityKind } from "@/shared/lib/activity-summary";
import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { sameData } from "@/shared/lib/same-data";
import { useStableHandlers } from "@/shared/lib/use-stable-handlers";

import { AgentBubble } from "./agent-bubble";
import { ChatFindContext } from "./chat-find";
import { ChatFind, type FindEntries } from "./chat-find-bar";
import { compactionSlots, placeSlots, type CompactionSlot, type SlotPlace } from "./compaction-slots";
import { CliAccountTextContext, MessageActions, storedAccountText } from "./message-actions";
import { SelectionCite } from "./selection-cite";
import { copyAsMarkdown } from "./selection-markdown";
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
  TurnAccount,
} from "./types";

type Pair = TranscriptPair<AgentMessage>;

// A finished turn draws again only when a prop of it changes. So a function here that
// draws or labels something must be a new one when its output changes, and only then.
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
  /**
   * What an agent message shows after its text once its turn ends, such as the files it edited.
   * `last` is true for the last of `messages`.
   */
  renderAfterContent?: (msg: AgentMessage, last: boolean) => React.ReactNode;
  /** What an agent message shows before its answer, while it streams too. */
  renderBeforeAnswer?: (msg: AgentMessage, last: boolean) => React.ReactNode;
  animatePairs?: boolean;
  trailing?: React.ReactNode;
  /** Take the chat back to before the user message at `index`; no "Edit from here" button without it. */
  onRewind?: (index: number) => void;
  /** Keeps the "Edit from here" buttons on view but off, while the chat works. */
  rewindDisabled?: boolean;
  /** User messages before this index have no "Edit from here" button: a fork took them from its source. */
  rewindFrom?: number;
  /** Start a new chat after the reply at `index`; no fork button without it. */
  onFork?: (index: number) => void;
  /** An action beside Copy under an agent message. Keep it stable: a new function draws every turn again. */
  renderReplyAction?: (msg: AgentMessage) => React.ReactNode;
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
  /** What the message details show for a turn's CLI account; see `CliAccountTextContext`. */
  cliAccountText?: (account: TurnAccount) => string | null;
  /** Cmd+F (Ctrl+F) finds text in this chat, also in its folded work. */
  find?: boolean;
  findEntries?: FindEntries;
  /** Put selected agent text, as Markdown, into the next message; no button without it. */
  onCite?: (markdown: string) => void;
  /** Ask about selected agent text in a side chat; no button without it. */
  onAskSide?: (markdown: string) => void;
}

// The server and the hydrating client both see a time of 0, so no
// separator depends on a clock; the client's real time follows at once.
const serverNow = () => 0;

// Owns the "messages → user/agent pairs → bubbles" glue that was duplicated
// between the generalist and code-agent panels. The trailing slot keeps
// panel-specific UI (approval cards, breadcrumb, error rows) composable.
export function ChatTranscript({
  trailing,
  toolNames,
  cliAccountText = storedAccountText,
  editAndResend,
  onRewind,
  onFork,
  find = false,
  findEntries,
  onCite,
  onAskSide,
  ...turns
}: ChatTranscriptProps) {
  const { messages, streaming } = turns;
  const [query, setQuery] = React.useState("");
  // The host lays its children out itself, so the chat finds its box from here.
  const marker = React.useRef<HTMLSpanElement>(null);
  React.useEffect(() => {
    const chat = marker.current?.parentElement;
    chat?.addEventListener("copy", copyAsMarkdown);
    return () => chat?.removeEventListener("copy", copyAsMarkdown);
  }, []);
  const handlers = useStableHandlers({
    rewind: (index: number) => onRewind?.(index),
    fork: (index: number) => onFork?.(index),
    regenerate: (index: number) => {
      const sent = messages[index];
      if (streaming || !sent) return;
      editAndResend(
        index,
        asMessage({ text: sent.content, modelParts: sent.modelParts ?? NO_PARTS }),
        sent.modelTags,
      );
    },
  });
  return (
    <ToolNamesContext.Provider value={toolNames ?? null}>
      <span ref={marker} hidden />
      <CliAccountTextContext.Provider value={cliAccountText}>
        <ChatFindContext.Provider value={query}>
          <Turns
            {...turns}
            onRegenerate={handlers.regenerate}
            onRewind={onRewind && handlers.rewind}
            onFork={onFork && handlers.fork}
          />
        </ChatFindContext.Provider>
      </CliAccountTextContext.Provider>
      {find && <ChatFind marker={marker} onQuery={setQuery} findEntries={findEntries} />}
      {onCite && <SelectionCite marker={marker} onCite={onCite} onAskSide={onAskSide} />}
      {trailing}
    </ToolNamesContext.Provider>
  );
}

type TurnsProps = Omit<ChatTranscriptProps, "trailing" | "toolNames" | "cliAccountText" | "editAndResend" | "find" | "findEntries" | "onCite" | "onAskSide"> & {
  onRegenerate: (index: number) => void;
};

// Apart from the trailing slot, which is new on each render of the host, so a
// key press in the host's composer draws no turn.
const Turns = React.memo(function Turns({
  messages,
  streaming,
  thinking,
  compacting,
  ...shared
}: TurnsProps) {
  const fold = useDevicePrefs().foldBackgroundUpdates;
  const pairs = React.useMemo(() => pairMessages(messages, fold, streaming), [messages, fold, streaming]);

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

  const rows = pairs.map((pair) => {
    const latest = pair.key === latestAgentKey;
    const separatorAt = separators.get(pair.key) ?? null;
    return (
      <Turn
        key={pair.key}
        {...shared}
        pair={pair}
        agentIndex={pair.agent ? messages.indexOf(pair.agent) : -1}
        last={pair.agent !== null && pair.agent === messages.at(-1)}
        streaming={streaming && latest}
        thinking={latest ? thinking : undefined}
        compacting={streaming && latest ? compacting : undefined}
        compactions={compactionsByPair.get(pair.key)}
        separatorAt={separatorAt}
        // Only a separator reads the clock, so a tick draws no other turn.
        now={separatorAt === null ? 0 : now}
      />
    );
  });
  // A turn has no exit motion and moves no other turn. The default gives every
  // turn a new presence context on each render, which draws them all again.
  return shared.animatePairs ? (
    <AnimatePresence initial={false} presenceAffectsLayout={false}>
      {rows}
    </AnimatePresence>
  ) : (
    rows
  );
});

type TurnProps = Omit<TurnsProps, "messages"> & {
  pair: Pair;
  agentIndex: number;
  /** The pair's reply is the chat's last message. */
  last: boolean;
  compactions?: ReadonlyArray<{ slot: CompactionSlot; place: SlotPlace }>;
  separatorAt: number | null;
  now: number;
};

// Each new `messages` array builds the pairs and the compaction rows again.
const sameTurn = (a: TurnProps, b: TurnProps) =>
  Object.keys(a).length === Object.keys(b).length &&
  (Object.keys(b) as Array<keyof TurnProps>).every((name) =>
    name === "pair" || name === "compactions"
      ? sameData(a[name], b[name])
      : Object.is(a[name], b[name]),
  );

// One turn. A reply that streams changes only the last one.
const Turn = React.memo(function Turn({
  pair,
  agentIndex,
  last,
  streaming,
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
  onRegenerate,
  onRewind,
  rewindDisabled,
  rewindFrom = 0,
  onFork,
  renderReplyAction,
  editable = true,
  compactions,
  renderCompaction,
  compacting,
  renderBeforeUser,
  answeredQuestion,
  separatorAt,
  now,
}: TurnProps) {
  const agentMsg = pair.agent;
  const agentText = agentMsg?.content.trim() ?? "";
  const showActions =
    agentMsg !== null &&
    !streaming &&
    (agentText.length > 0 || Boolean(agentMsg.model));

  // The send → first-token gap: mirrors exactly when AgentBubble collapses to
  // null (no text, tools, or reasoning yet). The ember stands in for that
  // empty placeholder and is unmounted the moment any of those signals lands.
  const hasThinking = agentMsg?.thinkingSegments
    ? agentMsg.thinkingSegments.some(
        (s) => s.reasoning || (streaming && s.startedAt),
      )
    : Boolean(
        thinking &&
          (thinking.reasoning || (thinking.streaming && thinking.startedAt)),
      );
  // A turn with a history shows Codex's own "Thinking" line from the start.
  const isWaitingFirstToken =
    !compacting &&
    !(renderToolCall && isStepCall) &&
    streaming &&
    agentText.length === 0 &&
    !(agentMsg?.toolCalls?.length ?? 0) &&
    !hasThinking;

  const rows = (place: SlotPlace) =>
    renderCompaction &&
    compactions
      ?.filter((row) => row.place === place)
      .map(({ slot }) => (
        <React.Fragment key={slot.anchor}>{renderCompaction(slot.entry)}</React.Fragment>
      ));

  const answered = pair.user ? answeredQuestion?.(pair.user.index) : null;
  const userIndex = pair.user?.index ?? -1;
  const rewind = onRewind && userIndex >= rewindFrom ? () => onRewind(userIndex) : undefined;
  const body = (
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
            rewindDisabled={rewindDisabled}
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
            rewindDisabled={rewindDisabled}
          />
        ))}
      {rows("afterUser")}
      {compacting}

      {agentMsg && (
        <div className="flex">
          <div
            data-agent-reply=""
            className="flex w-full min-w-0 flex-col items-start gap-1.5 pt-1"
          >
            {isWaitingFirstToken && <TtftIndicator />}
            <AgentBubble
              msg={agentMsg}
              earlier={pair.earlier}
              kept={pair.kept}
              thinking={thinking}
              streaming={streaming}
              renderToolCall={renderToolCall}
              isStepCall={isStepCall}
              stepKind={stepKind}
              stepLabel={stepLabel}
              toolCallsBeforeContent={toolCallsBeforeContent}
              showTodoCalls={showTodoCalls}
              allowLink={allowLink}
              afterContent={
                streaming || !renderAfterContent ? undefined : pair.wakes ? (
                  // Each folded turn keeps its edited-files card on view.
                  [...pair.earlier, agentMsg].map((m, i) => (
                    <React.Fragment key={i}>{renderAfterContent(m, last && m === agentMsg)}</React.Fragment>
                  ))
                ) : (
                  renderAfterContent(agentMsg, last)
                )
              }
              beforeAnswer={renderBeforeAnswer?.(agentMsg, last)}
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
                    ? () => pair.user && onRegenerate(pair.user.index)
                    : undefined
                }
                onFork={onFork && agentIndex >= 0 ? () => onFork(agentIndex) : undefined}
                afterCopy={renderReplyAction?.(agentMsg)}
              />
            )}
          </div>
        </div>
      )}
      {rows("after")}
    </>
  );
  return animatePairs ? (
    <motion.div
      data-user-message={pair.user?.index}
      initial={{ opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.18, ease: [0.2, 0.8, 0.2, 1] }}
      className="space-y-3"
    >
      {body}
    </motion.div>
  ) : (
    <div data-user-message={pair.user?.index} className="space-y-3">
      {body}
    </div>
  );
}, sameTurn);
