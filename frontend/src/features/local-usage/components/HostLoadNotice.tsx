"use client";

import * as React from "react";
import { useRouter } from "next/navigation";

import { engineCall, useEngineRead } from "@/features/local-engine";
import { forceStopEngineChat, knownEngineChat } from "@/features/local-engine/chats";
import type { HostLoad } from "@/features/local-engine/types";
import { ChatMoveButton } from "@/features/machine-handoff";
import { formatBytes } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { chatHref } from "@/shared/ui/agent/file-mentions";
import { Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverClose, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { agentUse, tellHostLoad } from "../lib/host-load";
import { HIDE_CHOICES, hideWarning, readHidden, shownWarnings, storeHidden, type HideChoice } from "../lib/host-notice";

const READ_MS = 30_000;
const HIDDEN_KEY = "skynet:hidden-host-load";
const read = async () => ({ load: await engineCall<HostLoad | null>("keepAwake", "load"), at: Date.now() });

type Problem = HostLoad["problems"][number];

const TITLES = {
  memory: "localUsage.host.memory",
  disk: "localUsage.host.disk",
  cpu: "host_load.cpu",
  io: "host_load.io",
} as const;

function explain(kind: Problem["kind"], load: HostLoad): string {
  if (kind === "cpu") return msg("host_load.cpu_text");
  if (kind === "io") return msg("host_load.io_text");
  if (kind === "disk")
    return load.diskFreeBytes === null
      ? msg("host_load.disk_text")
      : msg("localUsage.host.diskText", { free: formatBytes(load.diskFreeBytes) });
  return load.agentsMemoryBytes === null
    ? msg("host_load.memory_text")
    : msg("localUsage.host.memoryText", { used: formatBytes(load.agentsMemoryBytes) });
}

function AgentRow({ agent, rankedBy }: { agent: HostLoad["agents"][number]; rankedBy: HostLoad["rankedBy"] }) {
  const router = useRouter();
  const [stopping, setStopping] = React.useState(false);
  const { chatId } = agent;
  const stop = async () => {
    if (!chatId) return;
    setStopping(true);
    await forceStopEngineChat(chatId);
    setStopping(false);
  };
  return (
    <li className="flex min-w-0 flex-wrap items-center justify-end gap-x-2 text-xs">
      {chatId ? (
        <PopoverClose asChild>
          <button
            type="button"
            className="min-w-18 flex-1 cursor-pointer truncate text-start hover:underline"
            onClick={() => router.push(chatHref(chatId))}
          >
            <bdi>{knownEngineChat(chatId)?.title || agent.agent}</bdi>
          </button>
        </PopoverClose>
      ) : (
        <span className="min-w-0 flex-1 truncate">{msg("host_load.shared", { agent: agent.agent })}</span>
      )}
      <span className="shrink-0 text-muted-foreground tabular-nums">{agentUse(agent, rankedBy)}</span>
      {chatId && (
        <>
          <ChatMoveButton chat={chatId} />
          <Button type="button" variant="ghost" size="xs" disabled={stopping} aria-busy={stopping} onClick={() => void stop()}>
            {msg("agent.force_stop.action")}
          </Button>
        </>
      )}
    </li>
  );
}

/** Hides the warnings that show, and gives the new list of hidden ones. */
function storeChoice(shown: HostLoad["problems"], choice: HideChoice) {
  const now = Date.now();
  const next = shown.reduce((all, problem) => hideWarning(all, problem, choice, now), readHidden(HIDDEN_KEY));
  storeHidden(next, HIDDEN_KEY);
  return next;
}

/** A mark at the end of the account row while this computer is short of memory, disk space or processor time. */
export function HostLoadNotice({ tooltipSide }: { tooltipSide?: "top" | "right" | "left" }) {
  const { data, failed } = useEngineRead(read, READ_MS);
  const [hidden, setHidden] = React.useState(() => readHidden(HIDDEN_KEY));
  // An old measurement is not a warning about now.
  const load = failed || !data ? null : data.load;
  React.useEffect(() => {
    tellHostLoad(load);
    return () => tellHostLoad(null);
  }, [load]);
  if (!load || !data) return null;

  const shown = shownWarnings(load.problems, hidden, data.at);
  const [first] = shown;
  if (!first) return null;
  const hide = (choice: HideChoice) => {
    setHidden(storeChoice(shown, choice));
  };
  const title = msg(TITLES[first.kind]);
  return (
    <Popover>
      <TooltipButton tooltip={title} side={tooltipSide}>
        <PopoverTrigger asChild>
          <Button type="button" variant="ghost" size="icon-sm" aria-label={title}>
            <Warning className="size-4 text-[var(--warning)]" aria-hidden="true" />
          </Button>
        </PopoverTrigger>
      </TooltipButton>
      <PopoverContent side="top" align="end" aria-label={title} className="flex w-80 flex-col gap-3 p-3">
        {shown.map(({ kind }) => (
          <div key={kind}>
            <p className="text-sm font-medium">{msg(TITLES[kind])}</p>
            <p className="mt-1 text-xs text-muted-foreground">{explain(kind, load)}</p>
          </div>
        ))}
        {load.agents.length > 0 && (
          <ul className="flex flex-col gap-1">
            {load.agents.map((agent, index) => (
              <AgentRow key={agent.chatId ?? `${agent.agent}:${index}`} agent={agent} rankedBy={load.rankedBy} />
            ))}
          </ul>
        )}
        <div className="flex flex-wrap items-center gap-1 border-t border-border/60 pt-2 text-xs text-muted-foreground">
          <span>{msg("localUsage.host.hide")}</span>
          {HIDE_CHOICES.filter(([choice]) => choice !== "clear" || shown.every(({ since }) => since !== null)).map(
            ([choice, label]) => (
              <Button key={choice} type="button" variant="ghost" size="xs" onClick={() => hide(choice)}>
                {msg(label)}
              </Button>
            ),
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}
