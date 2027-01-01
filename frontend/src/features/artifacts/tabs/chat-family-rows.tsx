"use client";

import { useRouter } from "next/navigation";
import * as React from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall } from "@/features/local-engine";
import type { FamilyMember } from "@/features/local-engine/types";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { AGENT_STOP_CLASS, AgentChatRow } from "@/shared/ui/agent/agent-chat-frame";
import { chatHref } from "@/shared/ui/agent/file-mentions";
import { AgentRobot, ArrowUUpLeft, GitFork, GitMerge } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

import { elapsedMs, type BackgroundState } from "../lib/background-tasks";
import { useOpenSideThread } from "./use-open-side-thread";

/** The state that the row of an agent shows. An agent that waits for the user still runs. */
export function agentState({ status }: FamilyMember): BackgroundState {
  if (status === "failed" || status === "stopped") return status;
  return status === "queued" || status === "running" || status === "waiting" ? "running" : "done";
}

/** Stops an agent that a chat of the engine started. */
export async function stopAgent(chatId: string, agent: FamilyMember): Promise<void> {
  try {
    await engineCall("turns", "stopSubagent", chatId, agent.subagentId);
  } catch {
    toast.error(msg("agent.background.stop_failed"));
  }
}

/** An agent with a chat of its own. The row opens that chat beside `chatKey`, or in its place. */
export function AgentMemberRow({
  chatKey,
  agent,
  report,
  now,
  format,
  onStop,
}: {
  chatKey: string | null;
  agent: FamilyMember;
  report: string | null;
  now: number;
  format: (ms: number) => string;
  onStop: () => void;
}) {
  const open = useOpenSideThread(chatKey);
  const may = usePairedMay("POST /local/engine/v1/turns/stopSubagent");
  const title = agent.title ?? msg("agent.subagents.unnamed");
  const state = agentState(agent);
  const time = (value: string | null) => (value ? Date.parse(value) : null);
  const startedAt = time(agent.startedAt);
  const reports =
    state !== "running" || agent.wakesParent === null
      ? null
      : msg(agent.wakesParent === "always" ? "agent.family.wakes" : "agent.family.awaited");
  return (
    <AgentChatRow
      id={agent.chatId}
      name={title}
      icon={
        <span
          role="img"
          aria-label={msg("agent.background.kind.subagent")}
          className="inline-flex shrink-0 text-muted-foreground"
        >
          <AgentRobot className="size-3.5" aria-hidden="true" />
        </span>
      }
      state={state}
      waiting={agent.status === "waiting"}
      elapsed={startedAt && elapsedMs(startedAt, time(agent.completedAt), state === "running", now)}
      format={format}
      detail={report ?? reports}
      model={{ modelId: agent.model, effort: null }}
      openLabel={formatMsg("agent.subagents.open_named", { title })}
      onOpen={() => open(agent.chatId)}
      onOpenAlternate={() => open(agent.chatId, true)}
      onStop={agent.canStop && may ? onStop : undefined}
    />
  );
}

const RELATIONS = {
  parent: { Icon: ArrowUUpLeft, label: "agent.family.parent" },
  fork: { Icon: GitFork, label: "agent.family.fork" },
  transfer: { Icon: GitFork, label: "agent.family.transfer" },
} as const satisfies Record<string, { Icon: typeof GitFork; label: MessageKey }>;

/** The members that are chats and not agents. Side chats have a tab of their own. */
export function relatedChats(members: readonly FamilyMember[]): readonly FamilyMember[] {
  return members.filter((member) => member.relation in RELATIONS && !member.sideChat && member.exists);
}

/** Puts the last reply of `chatId` into the chat that it came from, and opens that chat. */
function MergeBack({ chatId, into, title }: { chatId: string; into: string; title: string }) {
  const router = useRouter();
  const may = usePairedMay("POST /local/engine/v1/threads/mergeBack");
  const [busy, setBusy] = React.useState(false);
  // The merge can end after the person opened another chat or tab, and must not move them then.
  const here = React.useRef(false);
  React.useEffect(() => {
    here.current = true;
    return () => {
      here.current = false;
    };
  }, []);
  const label = formatMsg("chat_family.merge_back", { title });
  const merge = async () => {
    setBusy(true);
    try {
      await engineCall("threads", "mergeBack", chatId);
      toast.success(msg("chat_family.merged"));
      if (here.current) router.push(chatHref(into));
    } catch (error) {
      const refused = error instanceof EngineError && error.code === "refused";
      toast.error(msg(refused ? "side_chats.add_refused" : "chat_family.merge_failed"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <TooltipButton tooltip={label}>
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        aria-label={label}
        disabled={!may || busy}
        onClick={() => void merge()}
        className={AGENT_STOP_CLASS}
      >
        <GitMerge className="size-3.5" aria-hidden="true" />
      </Button>
    </TooltipButton>
  );
}

/** The chat that this one came from, and the chats that came from it. */
export function RelatedChats({
  chatId,
  chats,
  mergeBackInto,
}: {
  chatId: string | null;
  chats: readonly FamilyMember[];
  /** The chat that can take the last reply of this one, or null. */
  mergeBackInto: string | null;
}) {
  const router = useRouter();
  return (
    <section data-section="related" className="flex flex-col gap-1">
      <h3 className="px-2 text-xs! font-medium! text-muted-foreground">
        {msg("agent.family.title")}
      </h3>
      <ul className="flex flex-col">
        {chats.map((chat) => {
          const title = chat.title ?? msg("agent.slash.untitled");
          const { Icon, label } = RELATIONS[chat.relation as keyof typeof RELATIONS];
          return (
            <AgentChatRow
              key={chat.chatId}
              id={chat.chatId}
              name={title}
              icon={<Icon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />}
              state={agentState(chat) === "running" ? "running" : null}
              waiting={chat.status === "waiting"}
              elapsed={null}
              format={String}
              detail={msg(label)}
              openLabel={formatMsg("agent.subagents.open_named", { title })}
              onOpen={() => router.push(chatHref(chat.chatId))}
              actions={
                chatId &&
                chat.chatId === mergeBackInto && (
                  <MergeBack chatId={chatId} into={mergeBackInto} title={title} />
                )
              }
            />
          );
        })}
      </ul>
    </section>
  );
}
