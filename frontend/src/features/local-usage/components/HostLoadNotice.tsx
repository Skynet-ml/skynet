"use client";

import * as React from "react";
import { useRouter } from "next/navigation";

import { engineCall, useEngineRead } from "@/features/local-engine";
import { forceStopEngineChat, forceStopLinkedChat, knownEngineChat } from "@/features/local-engine/chats";
import type { HostLoad, LinkedLoad } from "@/features/local-engine/types";
import { ChatMoveButton } from "@/features/machine-handoff";
import { formatBytes } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { chatHref } from "@/shared/ui/agent/file-mentions";
import { Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverClose, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { agentUse, tellHostLoad } from "../lib/host-load";
import { HIDE_CHOICES, hideWarning, readHidden, shownWarnings, storeHidden, type HideChoice } from "../lib/host-notice";

const READ_MS = 30_000;
const HIDDEN_KEY = "skynet:hidden-host-load";
const read = async () => ({ load: await engineCall<HostLoad | null>("keepAwake", "load"), at: Date.now() });
const readThere = async () => ({ loads: await engineCall<readonly LinkedLoad[]>("computerLinks", "loads"), at: Date.now() });

// The chat of a linked computer opens seldom, and the sidebar loads on each page.
const MovedChatDialog = React.lazy(async () => ({
  default: (await import("@/features/machine-handoff/moved-chat")).MovedChatDialog,
}));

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

function AgentRow({
  agent,
  rankedBy,
  titles,
  onOpenThere,
}: {
  agent: HostLoad["agents"][number];
  rankedBy: HostLoad["rankedBy"];
  /** The names of the chats of a linked computer. */
  titles?: LinkedLoad["titles"];
  onOpenThere: (chatId: string) => void;
}) {
  const router = useRouter();
  const [stopping, setStopping] = React.useState(false);
  const { chatId } = agent;
  const mayStop = usePairedMay("POST /local/engine/v1/turns/forceStop");
  const stop = async () => {
    if (!chatId) return;
    setStopping(true);
    await (titles ? forceStopLinkedChat : forceStopEngineChat)(chatId);
    setStopping(false);
  };
  return (
    <li className="flex min-w-0 flex-wrap items-center justify-end gap-x-2 text-xs">
      {chatId ? (
        <PopoverClose asChild>
          <button
            type="button"
            className="min-w-18 flex-1 cursor-pointer truncate text-start hover:underline"
            onClick={() => (titles ? onOpenThere(chatId) : router.push(chatHref(chatId)))}
          >
            <bdi>{(titles ? titles[chatId] : knownEngineChat(chatId)?.title) || agent.agent}</bdi>
          </button>
        </PopoverClose>
      ) : (
        <span className="min-w-0 flex-1 truncate">{msg("host_load.shared", { agent: agent.agent })}</span>
      )}
      <span className="shrink-0 text-muted-foreground tabular-nums">{agentUse(agent, rankedBy)}</span>
      {chatId && (
        <>
          {!titles && <ChatMoveButton chat={chatId} />}
          <Button type="button" variant="ghost" size="xs" disabled={stopping || !mayStop} aria-busy={stopping} onClick={() => void stop()}>
            {msg("agent.force_stop.action")}
          </Button>
        </>
      )}
    </li>
  );
}

/** One computer with a problem: this one, or a linked one by its name. */
interface Place {
  /** Before the kind of a hidden warning, because each computer has its own hides. */
  prefix: string;
  linked: { name: string; titles: LinkedLoad["titles"] } | null;
  load: HostLoad;
  shown: readonly Problem[];
}

const titleOf = (kind: Problem["kind"], { linked }: Place) =>
  msg(linked && kind === "cpu" ? "host_load.cpu_there" : TITLES[kind]);

/** Hides the warnings of a computer that show, and gives the new list of hidden ones. */
function storeChoice({ prefix, shown }: Place, choice: HideChoice) {
  const now = Date.now();
  const next = shown.reduce(
    (all, { kind, since }) => hideWarning(all, { kind: prefix + kind, since }, choice, now),
    readHidden(HIDDEN_KEY),
  );
  storeHidden(next, HIDDEN_KEY);
  return next;
}

function PlaceSection({
  place,
  onHide,
  onOpenThere,
}: {
  place: Place;
  onHide: (choice: HideChoice) => void;
  onOpenThere: (chatId: string) => void;
}) {
  const { linked, load, shown } = place;
  return (
    <section className="flex flex-col gap-3" aria-label={linked?.name}>
      {linked && (
        <h3 dir="auto" className="truncate text-xs! font-medium! text-muted-foreground">
          {linked.name}
        </h3>
      )}
      {shown.map(({ kind }) => (
        <div key={kind}>
          <p className="text-sm font-medium">{titleOf(kind, place)}</p>
          <p className="mt-1 text-xs text-muted-foreground">{explain(kind, load)}</p>
        </div>
      ))}
      {load.agents.length > 0 && (
        <ul className="flex flex-col gap-1">
          {load.agents.map((agent, index) => (
            <AgentRow
              key={agent.chatId ?? `${agent.agent}:${index}`}
              agent={agent}
              rankedBy={load.rankedBy}
              titles={linked?.titles}
              onOpenThere={onOpenThere}
            />
          ))}
        </ul>
      )}
      <div className="flex flex-wrap items-center gap-1 border-t border-border/60 pt-2 text-xs text-muted-foreground">
        <span>{msg("localUsage.host.hide")}</span>
        {HIDE_CHOICES.filter(([choice]) => choice !== "clear" || shown.every(({ since }) => since !== null)).map(
          ([choice, label]) => (
            <Button key={choice} type="button" variant="ghost" size="xs" onClick={() => onHide(choice)}>
              {msg(label)}
            </Button>
          ),
        )}
      </div>
    </section>
  );
}

/** A mark at the end of the account row while this computer or a linked one is short of memory, disk space or processor time. */
export function HostLoadNotice({ tooltipSide }: { tooltipSide?: "top" | "right" | "left" }) {
  const here = useEngineRead(read, READ_MS);
  const there = useEngineRead(readThere, READ_MS);
  const [hidden, setHidden] = React.useState(() => readHidden(HIDDEN_KEY));
  // The chat stays open when its computer has no problem any more.
  const [openThere, setOpenThere] = React.useState<{ chatId: string; machine: string } | null>(null);
  // An old measurement is not a warning about now.
  const load = here.failed || !here.data ? null : here.data.load;
  React.useEffect(() => {
    tellHostLoad(load);
    return () => tellHostLoad(null);
  }, [load]);

  const placeOf = (prefix: string, linked: Place["linked"], its: HostLoad, at: number): Place => ({
    prefix,
    linked,
    load: its,
    shown: its.problems.filter(({ kind, since }) => shownWarnings([{ kind: prefix + kind, since }], hidden, at).length > 0),
  });
  const places = [
    ...(load && here.data ? [placeOf("", null, load, here.data.at)] : []),
    ...(there.failed || !there.data
      ? []
      : there.data.loads.map(({ environmentId, name, titles, load: its }) =>
          placeOf(`${environmentId}:`, { name, titles }, its, there.data!.at),
        )),
  ].filter(({ shown }) => shown.length > 0);

  const [first] = places;
  const problem = first && titleOf(first.shown[0]!.kind, first);
  const title = first?.linked ? formatMsg("host_load.there", { name: first.linked.name, problem: problem! }) : problem;
  return (
    <>
      {first && (
        <Popover>
          <TooltipButton tooltip={title!} side={tooltipSide}>
            <PopoverTrigger asChild>
              <Button type="button" variant="ghost" size="icon-sm" aria-label={title!}>
                <Warning className="size-4 text-[var(--warning)]" aria-hidden="true" />
              </Button>
            </PopoverTrigger>
          </TooltipButton>
          <PopoverContent
            side="top"
            align="end"
            aria-label={title}
            className="flex max-h-[min(32rem,70dvh)] w-80 max-w-[calc(100vw-1rem)] flex-col gap-4 overflow-y-auto p-3"
          >
            {places.map((place) => (
              <PlaceSection
                key={place.prefix}
                place={place}
                onHide={(choice) => setHidden(storeChoice(place, choice))}
                onOpenThere={(chatId) => setOpenThere({ chatId, machine: place.linked!.name })}
              />
            ))}
          </PopoverContent>
        </Popover>
      )}
      {openThere && (
        <React.Suspense fallback={null}>
          <MovedChatDialog {...openThere} open onOpenChange={(next) => !next && setOpenThere(null)} />
        </React.Suspense>
      )}
    </>
  );
}
