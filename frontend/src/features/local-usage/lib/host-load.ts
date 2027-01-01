import { useSyncExternalStore } from "react";

import type { HostLoad } from "@/features/local-engine/types";
import { formatBytes } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";

let load: HostLoad | null = null;
const listeners = new Set<() => void>();

/** The notice in the sidebar reads the load. The chat rows follow it from here. */
export function tellHostLoad(next: HostLoad | null): void {
  load = next;
  for (const listener of listeners) listener();
}

/** The memory of an agent, or its processor cores when the computer is short of those. */
export function agentUse(agent: HostLoad["agents"][number], rankedBy: HostLoad["rankedBy"]): string {
  return rankedBy === "memory" || agent.cpuCores === null
    ? formatBytes(agent.memoryBytes)
    : formatMsg("host_load.cores", { count: agent.cpuCores });
}

function noteOf(chatId: string): string | null {
  if (!load?.heavyChats.includes(chatId)) return null;
  const agent = load.agents.find((item) => item.chatId === chatId);
  if (!agent) return null;
  return msg(load.rankedBy === "memory" ? "host_load.chat_memory" : "host_load.chat_cpu", {
    used: agentUse(agent, load.rankedBy),
  });
}

function follow(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** What to say on the row of a chat whose agent makes this computer slow; null for each other chat. */
export function useHeavyChatNote(chatId: string): string | null {
  return useSyncExternalStore(
    follow,
    () => noteOf(chatId),
    () => null,
  );
}
