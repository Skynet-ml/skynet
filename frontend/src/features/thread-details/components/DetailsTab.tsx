"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { ProjectActionsMenu } from "@/features/artifacts/tabs/project-actions";
import { AgentMemberRow, agentState, RelatedChats, relatedChats, stopAgent } from "@/features/artifacts/tabs/chat-family-rows";
import { EmptyState, TabLoading, useTabWait } from "@/features/artifacts/tabs/empty-state";
import { openPaneTab, type TabProps, type TabView } from "@/features/artifacts/tabs/registry";
import { useOpenSideThread } from "@/features/artifacts/tabs/use-open-side-thread";
import { useEngineOn } from "@/features/devices";
import { engineCall, useEngineRead } from "@/features/local-engine";
import { knownEngineChat, onEngineChats, useBranchPull, useChatFamily, useTurnRecovery } from "@/features/local-engine/chats";
import { EngineGitCard } from "@/features/local-engine/files";
import type {
  ChatFamily,
  ChatSummary,
  ComputerLoad,
  DiagnosticsReport,
  LinkedPullRequest,
  LocalServer,
  ProjectRepository,
  RepositoryGitStatus,
  ScheduledTaskList,
  UsageLimit,
} from "@/features/local-engine/types";
import { formatReset } from "@/features/local-usage";
import { readDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { FOCUS_RING } from "@/shared/lib/focus-ring";
import { formatBytes, formatElapsed } from "@/shared/lib/formatters";
import { openAddress } from "@/shared/lib/in-app-links";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { limitPercent } from "@/shared/lib/usage-limit";
import { cn } from "@/shared/lib/utils";
import { contextPanel } from "@/shared/ui/agent/context-usage";
import { canOpenInEditor } from "@/shared/lib/desktop-editors";
import { openInEditor } from "@/shared/ui/agent/file-actions";
import { clockLocale } from "@/shared/ui/agent/message-time";
import { OpenInEditorItems } from "@/shared/ui/agent/open-in-editor-items";
import {
  CaretDown,
  ChatsCircle,
  Clock,
  Code,
  Folder,
  GitBranch,
  GitDiff,
  GitFork,
  GitPullRequest,
  Globe,
  Info,
  LinkBreak,
  Play,
  type Icon,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { ContextMenu, ContextMenuContent, ContextMenuTrigger } from "@/shared/ui/primitives/context-menu";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { ProgressBar } from "@/shared/ui/progress-bar";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Spinner } from "@/shared/ui/spinner";
import { HoverTooltip } from "@/shared/ui/tooltip-button";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

import { parseItems, type DetailsItemId } from "../lib/items";
import { useChatTasks } from "../lib/use-chat-tasks";
import { useWatch } from "../lib/use-watch";
import { AgentTasks } from "./AgentTasks";
import { DiskTooltip, diskSpace } from "./DiskTooltip";
import { ITEM_LABELS, ItemsMenu, type MenuPoint } from "./ItemsMenu";
import { WorktreeSetup } from "./WorktreeSetup";

type AddableRepository = Pick<ProjectRepository, "name" | "path">;

/** Rows of a list before "Show more", and how many each click adds. */
const FIRST_ROWS = 6;
const MORE_ROWS = 12;
const USAGE_EVERY_MS = 60_000;
/** Each read of the computer starts small programs, so it is slower than the diagnostics page. */
const COMPUTER_EVERY_MS = 10_000;

/** The engine's record of a chat, or null when the engine does not hold it. */
function useEngineChat(chatId: string | null | undefined): ChatSummary | null {
  return React.useSyncExternalStore(
    onEngineChats,
    () => (chatId && knownEngineChat(chatId)) || null,
    () => null,
  );
}

/** Whether the Details tab has something to show for this chat. */
export function useTakesDetails(chatId: string | null | undefined): boolean {
  return useEngineChat(chatId) !== null;
}

function Section({ id, title, children }: { id: DetailsItemId; title?: string; children: React.ReactNode }) {
  return (
    <section data-details-section={id} className="flex flex-col gap-1">
      {title && <h3 className="px-2 text-xs! font-medium! text-muted-foreground">{title}</h3>}
      {children}
    </section>
  );
}

const ROW = "flex min-h-8 w-full min-w-0 items-center gap-2 px-2 py-1 text-start text-sm";
const PRESSABLE = cn(ROW, "cursor-pointer hover:bg-muted", FOCUS_RING);

/** One fact: an icon, a name and a smaller value. It opens something when it has `onOpen` or `href`. */
function Row({
  icon: RowIcon,
  name,
  detail,
  onOpen,
  href,
}: {
  icon: Icon;
  name: string;
  detail?: React.ReactNode;
  onOpen?: () => void;
  href?: string;
}) {
  const content = (
    <>
      <RowIcon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
      <bdi className="min-w-0 flex-1 truncate">{name}</bdi>
      {detail && <span className="max-w-[60%] shrink-0 truncate text-xs text-muted-foreground">{detail}</span>}
    </>
  );
  if (href)
    return (
      <a href={href} target="_blank" rel="noreferrer" className={PRESSABLE}>
        {content}
      </a>
    );
  if (onOpen)
    return (
      <button type="button" onClick={onOpen} className={PRESSABLE}>
        {content}
      </button>
    );
  return <div className={ROW}>{content}</div>;
}

function Failure({ text, onRetry }: { text: string; onRetry: () => void }) {
  return (
    <InlineErrorRow message={text} action={<RetryIconButton label={msg("artifacts.retry")} onClick={onRetry} />} />
  );
}

/** Shows the first rows of a list, and more on each click. */
function useRows(count: number) {
  const [limit, setLimit] = React.useState(FIRST_ROWS);
  return {
    limit,
    more: count > limit && (
      <Button type="button" variant="ghost" size="xs" className="self-start" onClick={() => setLimit(limit + MORE_ROWS)}>
        {msg("shared.agent.show_more")}
      </Button>
    ),
  };
}

function Lines({ status }: { status: RepositoryGitStatus["status"] }) {
  const sum = (side: "added" | "removed") => status.files.reduce((total, file) => total + file[side], 0);
  return (
    <span dir="ltr" className="tabular-nums">
      <span className="text-[var(--success)]">+{sum("added")}</span>{" "}
      <span className="text-[var(--danger)]">-{sum("removed")}</span>
    </span>
  );
}

const PULL_STATES = {
  open: "local_engine.pulls.open",
  draft: "local_engine.pulls.draft",
  closed: "local_engine.pulls.closed",
  merged: "local_engine.pulls.merged",
} as const satisfies Record<string, MessageKey>;

function Branch({ status, chatId }: { status: RepositoryGitStatus["status"] | null; chatId: string }) {
  const pulls = useWatch<readonly LinkedPullRequest[]>("pullRequests", "watchLinks", [chatId]);
  const branchPull = useEngineChat(chatId)?.branchPull;
  const ofBranch = useBranchPull(chatId, branchPull);
  const rows = (pulls.value ?? []).map(({ url, title, repository, number, state, isDraft }) => ({
    url,
    name: title ?? `${repository} #${number}`,
    state: isDraft && state === "open" ? ("draft" as const) : state,
  }));
  if (branchPull && ofBranch && !rows.some(({ url }) => url === branchPull))
    rows.push({ url: branchPull, name: ofBranch.title, state: ofBranch.state });
  const { ahead = 0, behind = 0 } = status?.remote ?? {};
  const away = [
    ahead > 0 && formatMsg("local_engine.git.ahead", { count: ahead }),
    behind > 0 && formatMsg("local_engine.git.behind", { count: behind }),
  ].filter(Boolean);
  if (!status && !rows.length) return null;
  return (
    <Section id="branch" title={msg(ITEM_LABELS.branch)}>
      {status && (
        <Row
          icon={GitBranch}
          name={
            status.isRepository
              ? (status.branch ?? msg("local_engine.git.no_branch"))
              : msg("local_engine.git.no_repository")
          }
          detail={away.join(" · ")}
        />
      )}
      {rows.map((pull) => (
        <Row
          key={pull.url}
          icon={GitPullRequest}
          name={pull.name}
          detail={pull.state && msg(PULL_STATES[pull.state])}
          onOpen={() =>
            readDevicePrefs().pullLinksInApp
              ? openPaneTab({ kind: "pull-request", ref: pull.url, preview: false })
              : openAddress(pull.url)
          }
        />
      ))}
    </Section>
  );
}

function Servers({ chatId }: { chatId: string }) {
  const { value } = useWatch<readonly LocalServer[]>("browser", "watchServers", []);
  const servers = value?.filter((server) => server.chatId === chatId) ?? [];
  if (!servers.length) return null;
  return (
    <Section id="servers" title={msg(ITEM_LABELS.servers)}>
      {servers.map(({ url, name, host, port }) => (
        <Row key={url} icon={Globe} name={name ?? `${host}:${port}`} detail={name && `${host}:${port}`} href={url} />
      ))}
    </Section>
  );
}

function Automations({ chatId }: { chatId: string }) {
  const { value } = useWatch<ScheduledTaskList>("schedules", "watch", []);
  const { timeFormat } = useDevicePrefs();
  const tasks = value?.tasks.filter((task) => task.chatId === chatId || task.createdInChatId === chatId) ?? [];
  const { limit, more } = useRows(tasks.length);
  if (!tasks.length) return null;
  const when = new Intl.DateTimeFormat(clockLocale(getActiveIntlLocale(), timeFormat), {
    dateStyle: "short",
    timeStyle: "short",
  });
  return (
    <Section id="automations" title={msg(ITEM_LABELS.automations)}>
      {tasks.slice(0, limit).map(({ id, title, enabled, nextRunAt }) => (
        <Row
          key={id}
          icon={Clock}
          name={title}
          detail={
            enabled && nextRunAt
              ? formatMsg("chat_schedule.next", { when: when.format(new Date(nextRunAt)) })
              : !enabled && msg("chat_details.paused")
          }
        />
      ))}
      {more}
    </Section>
  );
}

/** Ends the chat's CLI session. The next message starts one that continues the conversation. */
function DisconnectSession({ chatId, working, onEnd }: { chatId: string; working: boolean; onEnd: () => Promise<void> }) {
  const [busy, setBusy] = React.useState(false);
  const may = usePairedMay("POST /local/engine/v1/turns/disconnect");
  const disconnect = async () => {
    setBusy(true);
    try {
      await engineCall("turns", "disconnect", chatId);
    } catch {
      toast.error(msg("chat_details.disconnect_session_failed"));
    }
    await onEnd();
    setBusy(false);
  };
  return (
    <button
      type="button"
      disabled={busy || working || !may}
      aria-busy={busy}
      onClick={() => void disconnect()}
      className={cn(PRESSABLE, "disabled:pointer-events-none disabled:opacity-50")}
    >
      <LinkBreak className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="min-w-0 flex-1 truncate">{msg("chat_details.disconnect_session")}</span>
    </button>
  );
}

function Lineage({
  chatId,
  family,
  working,
  shown,
}: {
  chatId: string;
  family: ChatFamily;
  working: boolean;
  shown: boolean;
}) {
  const { recovery, reload } = useTurnRecovery(chatId);
  const [past, setPast] = React.useState(false);
  const [now, setNow] = React.useState(Date.now);
  const agents = family.members.filter((member) => member.subagentId);
  const running = agents.filter((agent) => agentState(agent) === "running");
  const ended = agents.filter((agent) => agentState(agent) !== "running");
  const related = relatedChats(family.members);
  const { limit, more } = useRows(Math.max(related.length, running.length, past ? ended.length : 0));
  React.useEffect(() => {
    if (!running.length || !shown) return;
    const tick = () => setNow(Date.now());
    tick();
    const timer = setInterval(tick, 1_000);
    return () => clearInterval(timer);
  }, [running.length, shown]);
  if (!related.length && !agents.length && !recovery?.connected) return null;
  const list = (members: typeof agents) => (
    <ul className="flex flex-col">
      {members.slice(0, limit).map((agent) => (
        <AgentMemberRow
          key={agent.chatId}
          chatKey={chatId}
          agent={agent}
          report={null}
          now={now}
          format={formatElapsed}
          onStop={() => void stopAgent(chatId, agent)}
        />
      ))}
    </ul>
  );
  return (
    <Section id="lineage">
      {related.length > 0 && (
        <RelatedChats chatId={chatId} chats={related.slice(0, limit)} mergeBackInto={family.mergeBackInto} />
      )}
      {running.length > 0 && list(running)}
      {ended.length > 0 && (
        <button type="button" aria-expanded={past} onClick={() => setPast(!past)} className={PRESSABLE}>
          <CaretDown
            className={cn("size-3.5 shrink-0 text-muted-foreground", !past && "-rotate-90 rtl:rotate-90")}
            aria-hidden="true"
          />
          {formatMsg("chat_details.previous_agents", { count: ended.length })}
        </button>
      )}
      {past && list(ended)}
      {more}
      {recovery?.connected && <DisconnectSession chatId={chatId} working={working} onEnd={reload} />}
    </Section>
  );
}

function SideChatRows({ chatId, family }: { chatId: string; family: ChatFamily }) {
  const open = useOpenSideThread(chatId);
  const chats = family.members.filter((member) => member.sideChat && member.exists);
  const { limit, more } = useRows(chats.length);
  if (!chats.length) return null;
  return (
    <Section id="sideChats" title={msg(ITEM_LABELS.sideChats)}>
      {chats.slice(0, limit).map((chat) => (
        <Row
          key={chat.chatId}
          icon={ChatsCircle}
          name={chat.title ?? msg("agent.slash.untitled")}
          onOpen={() => open(chat.chatId)}
        />
      ))}
      {more}
    </Section>
  );
}

const compactCount = (tokens: number) =>
  new Intl.NumberFormat(getActiveIntlLocale(), { notation: "compact" }).format(tokens);

const LIMIT_NAMES = {
  session: "localUsage.window.5h",
  weekly: "localUsage.window.7d",
  monthly: "localUsage.window.month",
} as const satisfies Record<string, MessageKey>;

const readLimits = () => engineCall<readonly UsageLimit[]>("usage", "limits");

function Usage({ account, shown }: { account: string; shown: boolean }) {
  const { data, failed, reload } = useEngineRead(readLimits, USAGE_EVERY_MS, shown);
  const { usageLimitsAs } = useDevicePrefs();
  const locale = getActiveIntlLocale();
  const limits = data?.filter((limit) => limit.account === account && limit.usedPercent !== null) ?? [];
  if (!failed && !limits.length) return null;
  return (
    <Section id="usage" title={msg(ITEM_LABELS.usage)}>
      {failed ? (
        <Failure text={msg("chat_details.load_failed")} onRetry={() => void reload()} />
      ) : (
        limits.map(({ kind, label, modelIds, usedPercent, resetsAt }) => {
          const name = kind === "other" || modelIds ? label : msg(LIMIT_NAMES[kind]);
          const resets = resetsAt && formatReset(resetsAt, locale);
          const used = usedPercent ?? 0;
          const shown = limitPercent(used, usageLimitsAs);
          return (
            <div key={`${kind}:${label}`} className="flex flex-col gap-1 px-2 py-1 text-sm">
              <div className="flex min-w-0 gap-2">
                <bdi className="min-w-0 flex-1 truncate">{name}</bdi>
                <span className="text-xs text-muted-foreground tabular-nums">
                  {formatMsg(usageLimitsAs === "left" ? "localUsage.left" : "localUsage.used", {
                    percent: new Intl.NumberFormat(locale, { style: "percent" }).format(shown / 100),
                  })}
                </span>
              </div>
              <ProgressBar
                value={shown}
                size="sm"
                tone={used >= 100 ? "danger" : used >= 80 ? "warning" : "primary"}
                aria-label={name}
              />
              {resets && (
                <p className="text-xs text-muted-foreground">{formatMsg("localUsage.resets", { time: resets })}</p>
              )}
            </div>
          );
        })
      )}
    </Section>
  );
}

function ContextUse({ chatId, updatedAt }: { chatId: string; updatedAt: string }) {
  // The use changes with each turn, and each turn changes `updatedAt`.
  const read = React.useCallback(
    async () => ({
      updatedAt,
      report: await engineCall<Parameters<typeof contextPanel>[0]>("usage", "context", chatId),
    }),
    [chatId, updatedAt],
  );
  const { data, failed, reload } = useEngineRead(read);
  const panel = contextPanel(data?.report);
  if (!failed && !panel) return null;
  const label = msg(ITEM_LABELS.context);
  return (
    <Section id="context" title={label}>
      {panel ? (
        <div className="flex flex-col gap-1 px-2 py-1 text-xs text-muted-foreground">
          <span>
            {panel.window
              ? formatMsg("agent.context.tooltip_used", {
                  used: compactCount(panel.used),
                  window: compactCount(panel.window),
                })
              : formatMsg("agent.context.aria_tokens", { tokens: compactCount(panel.used) })}
          </span>
          {panel.percent !== null && (
            <ProgressBar
              value={panel.percent}
              size="sm"
              tone={panel.level === "critical" ? "danger" : panel.level === "warning" ? "warning" : "primary"}
              aria-label={label}
            />
          )}
        </div>
      ) : (
        <Failure text={msg("chat_details.load_failed")} onRetry={() => void reload()} />
      )}
    </Section>
  );
}

const readComputer = () => engineCall<DiagnosticsReport>("diagnostics", "read", false);

function Machine({ shown }: { shown: boolean }) {
  const { data, failed, reload } = useEngineRead(readComputer, COMPUTER_EVERY_MS, shown);
  const computer = data?.computer;
  if (!failed && !computer) return null;
  const locale = getActiveIntlLocale();
  const tone = (kind: ComputerLoad["shortOf"][number]) => (computer?.shortOf.includes(kind) ? "danger" : "primary");
  const part = (free: number | null, total: number | null) =>
    free === null || !total
      ? null
      : {
          used: Math.round(((total - free) / total) * 100),
          text: `${formatBytes(total - free)} / ${formatBytes(total)}`,
        };
  const space = computer ? diskSpace(computer) : null;
  const rows = computer && [
    {
      kind: "cpu" as const,
      label: msg("diagnostics.cpu"),
      value: computer.cpu === null ? null : { used: Math.round(computer.cpu), text: null },
    },
    {
      kind: "memory" as const,
      label: msg("diagnostics.memory"),
      value: part(computer.memoryFreeBytes, computer.memoryTotalBytes),
    },
    { kind: "disk" as const, label: msg("diagnostics.disk"), value: space && part(space.free, space.total) },
  ];
  return (
    <Section id="machine" title={msg(ITEM_LABELS.machine)}>
      {failed && <Failure text={msg("diagnostics.failed")} onRetry={() => void reload()} />}
      {!failed &&
        rows?.map(({ kind, label, value }) => {
          if (!value) return null;
          const onDisk = kind === "disk" && space !== null;
          const row = (
            <div
              key={kind}
              data-disk={onDisk || undefined}
              tabIndex={onDisk ? 0 : undefined}
              className={cn("flex flex-col gap-1 px-2 py-1 text-sm", onDisk && FOCUS_RING)}
            >
              <div className="flex min-w-0 gap-2">
                <span className="min-w-0 flex-1 truncate">{label}</span>
                <span dir="ltr" className="text-xs text-muted-foreground tabular-nums">
                  {value.text ?? new Intl.NumberFormat(locale, { style: "percent" }).format(value.used / 100)}
                </span>
              </div>
              <ProgressBar value={value.used} size="sm" tone={tone(kind)} aria-label={label} />
            </div>
          );
          if (!onDisk) return row;
          return (
            <HoverTooltip key={kind} label={<DiskTooltip computer={computer!} shown={space} />}>
              {row}
            </HoverTooltip>
          );
        })}
      {!failed && computer?.shortOf.includes("io") && (
        <p className="px-2 text-xs text-destructive">
          {`${msg("diagnostics.short_of")} · ${msg("diagnostics.short_io")}`}
        </p>
      )}
    </Section>
  );
}

function Tasks({ chatId, working }: { chatId: string; working: boolean }) {
  const { steps, failed, retry } = useChatTasks(chatId);
  if (!failed && !steps.length) return null;
  return (
    <Section id="tasks" title={msg(ITEM_LABELS.tasks)}>
      {failed ? (
        <Failure text={msg("chat_details.load_failed")} onRetry={retry} />
      ) : (
        <AgentTasks steps={steps} working={working} className={PRESSABLE} />
      )}
    </Section>
  );
}

/** The apps that can show the folder, as the rows of one kind of menu. */
function OpenInItems({ folder, menu }: { folder: string; menu: "dropdown" | "context" }) {
  const reveal = window.skynetDesktop?.revealFolder;
  return (
    <OpenInEditorItems
      menu={menu}
      onOpen={(editor) => openInEditor(folder, null, null, editor)}
      onShowInFiles={
        reveal &&
        (() =>
          void reveal(folder)
            .catch(() => false)
            .then((ok) => {
              if (!ok) toast.error(msg("shared.agent.open_file_failed", { path: folder }));
            }))
      }
    />
  );
}

/** A right-click on the children opens the folder in another app. A page that cannot do it keeps the menu of the browser. */
function OpenInOnRightClick({ folder, children }: { folder: string; children: React.ReactNode }) {
  if (!canOpenInEditor()) return children;
  return (
    <ContextMenu>
      <ContextMenuTrigger asChild>
        <div>{children}</div>
      </ContextMenuTrigger>
      <ContextMenuContent>
        <OpenInItems folder={folder} menu="context" />
      </ContextMenuContent>
    </ContextMenu>
  );
}

function OpenIn({ folder }: { folder: string }) {
  if (!canOpenInEditor()) return null;
  return (
    <Section id="openIn">
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button type="button" className={PRESSABLE}>
            <Code className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
            <span className="min-w-0 flex-1 truncate">{msg("chat_details.open_in")}</span>
            <CaretDown className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start">
          <OpenInItems folder={folder} menu="dropdown" />
        </DropdownMenuContent>
      </DropdownMenu>
    </Section>
  );
}

/** The repositories of a chat that has more than one, and the ones that its worktree can still get. */
function Repositories({
  chatId,
  repositories,
}: {
  chatId: string;
  repositories: readonly RepositoryGitStatus[];
}) {
  const read = React.useCallback(
    () => engineCall<readonly AddableRepository[]>("projects", "addableToWorktree", chatId),
    [chatId],
  );
  const { data: addable, reload } = useEngineRead(read);
  const mayAdd = usePairedMay("POST /local/engine/v1/projects/addToWorktree");
  const [adding, setAdding] = React.useState<string | null>(null);
  const add = async ({ name, path }: AddableRepository) => {
    setAdding(name);
    try {
      await engineCall("projects", "addToWorktree", chatId, path);
      await reload();
    } catch {
      toast.error(formatMsg("thread_details.repositories.failed", { name }));
    } finally {
      setAdding(null);
    }
  };
  if (repositories.length < 2 && !addable?.length && !adding) return null;
  return (
    <Section id="repositories" title={msg(ITEM_LABELS.repositories)}>
      {repositories.map(({ path, name, status }) => (
        <Row key={path} icon={GitBranch} name={name} detail={status.branch && <bdi>{status.branch}</bdi>} />
      ))}
      {(adding || !!addable?.length) && (
        <DropdownMenu onOpenChange={(open) => open && void reload()}>
          <DropdownMenuTrigger asChild>
            <button type="button" disabled={!mayAdd || adding !== null} className={PRESSABLE}>
              <GitFork className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
              <span role="status" className="min-w-0 flex-1 truncate">
                {adding
                  ? formatMsg("thread_details.repositories.adding", { name: adding })
                  : msg("thread_details.repositories.add")}
              </span>
              {adding ? (
                <Spinner name="worktree-repository-add" idle={null} className="size-3.5" />
              ) : (
                <CaretDown className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
              )}
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            {addable?.map((entry) => (
              <DropdownMenuItem key={entry.path} onSelect={() => void add(entry)}>
                <bdi>{entry.name}</bdi>
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </Section>
  );
}

function Details({ chat, paneShown }: { chat: ChatSummary; paneShown: boolean }) {
  const { id: chatId } = chat;
  const [point, setPoint] = React.useState<MenuPoint | null>(null);
  const items = parseItems(useDevicePrefs().chatDetails);
  const git = useWatch<readonly RepositoryGitStatus[]>("git", "watchRepositories", [chatId]);
  const { family, loading, failed, reload } = useChatFamily(chatId);
  const waiting = loading || (!git.value && !git.failed);
  const wait = useTabWait("chat-details", waiting, git.failed || failed, chatId);
  const shown = items.filter((item) => item.shown).map((item) => item.id);
  const folder = chat.worktreePath ?? chat.folder;
  const repositories = git.value ?? [];
  const main = repositories.find(({ path }) => path === "")?.status ?? null;
  const changed = repositories.filter(({ status }) => status.files.length > 0);
  const working = chat.status === "running" || chat.status === "waiting";
  const openChanges = () => openPaneTab({ kind: "changes", ref: null, preview: false });

  const sections: Record<DetailsItemId, React.ReactNode> = {
    workspace: (
      <Section id="workspace">
        <OpenInOnRightClick folder={folder}>
          <Row
            icon={Folder}
            name={chat.noProject ? msg("agent.workspace.none") : (folder.split(/[\\/]/).filter(Boolean).pop() ?? folder)}
            detail={msg(chat.worktreePath && !chat.noProject ? "agent.worktree.current_worktree" : "agent.workspace.this_computer")}
          />
          <p dir="ltr" className="px-2 text-xs break-all text-muted-foreground">
            {folder}
          </p>
        </OpenInOnRightClick>
        <WorktreeSetup chatId={chatId} shown={paneShown} />
      </Section>
    ),
    openIn: <OpenIn folder={folder} />,
    actions: (
      <Section id="actions">
        <ProjectActionsMenu chat={chatId} project={chat.folder} folder={folder}>
          <button type="button" className={PRESSABLE}>
            <Play className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
            <span className="min-w-0 flex-1 truncate">{msg("project_actions.title")}</span>
            <CaretDown className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
          </button>
        </ProjectActionsMenu>
      </Section>
    ),
    branch: <Branch status={main} chatId={chatId} />,
    gitActions: (
      <Section id="gitActions" title={msg(ITEM_LABELS.gitActions)}>
        <EngineGitCard
          chatId={chatId}
          onOpenPull={(url) => openPaneTab({ kind: "pull-request", ref: url, preview: false })}
        />
      </Section>
    ),
    repositories: <Repositories chatId={chatId} repositories={repositories} />,
    changes: main?.isRepository && (
      <Section id="changes" title={msg(ITEM_LABELS.changes)}>
        {changed.length === 0 ? (
          <Row icon={GitDiff} name={msg("nested_commit.clean")} />
        ) : (
          changed.map(({ path, name, status }) => (
            <Row
              key={path}
              icon={GitDiff}
              name={
                repositories.length > 1
                  ? `${name} · ${formatMsg("local_engine.git.changed", { count: status.files.length })}`
                  : formatMsg("local_engine.git.changed", { count: status.files.length })
              }
              detail={<Lines status={status} />}
              onOpen={openChanges}
            />
          ))
        )}
      </Section>
    ),
    servers: <Servers chatId={chatId} />,
    automations: <Automations chatId={chatId} />,
    lineage: family && <Lineage chatId={chatId} family={family} working={working} shown={paneShown} />,
    sideChats: family && <SideChatRows chatId={chatId} family={family} />,
    tasks: <Tasks chatId={chatId} working={working} />,
    usage: <Usage account={chat.model.account} shown={paneShown} />,
    context: <ContextUse chatId={chatId} updatedAt={chat.updatedAt} />,
    machine: <Machine shown={paneShown} />,
  };

  const chooseAtPointer = (event: React.MouseEvent) => {
    const target = event.target as HTMLElement;
    const chosen = window.getSelection();
    // A row with its own menu, a link, and text that the user wants to copy keep their menu.
    if (event.defaultPrevented || target.closest("input, textarea, [contenteditable='true'], a[href]")) return;
    if (chosen && !chosen.isCollapsed && event.currentTarget.contains(chosen.anchorNode)) return;
    event.preventDefault();
    setPoint({ x: event.clientX, y: event.clientY });
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto p-2" data-chat-details onContextMenu={chooseAtPointer}>
      <div className="flex justify-end">
        <ItemsMenu items={items} point={point} onPoint={setPoint} />
      </div>
      {waiting ? (
        <TabLoading
          rows={6}
          variant="titles"
          empty={formatMsg("artifacts.tab_empty", { tab: msg("artifacts.info.label") })}
          wait={wait}
        />
      ) : shown.length === 0 ? (
        <EmptyState icon={Info} text={msg("chat_details.none_chosen")} />
      ) : (
        <div className="flex flex-col gap-4">
          {git.failed && <Failure text={msg("nested_commit.failed_load")} onRetry={git.retry} />}
          {failed && !family && (
            <Failure text={msg("chat_details.load_failed")} onRetry={() => void reload()} />
          )}
          {shown.map((id) => (
            <React.Fragment key={id}>{sections[id]}</React.Fragment>
          ))}
        </div>
      )}
    </div>
  );
}

function DetailsBody({ ctx }: TabProps) {
  const engineOn = useEngineOn();
  const chat = useEngineChat(ctx.chatKey);
  // A saved tab comes back also after the user turns the engine off.
  if (!engineOn || !chat) return null;
  return <Details key={chat.id} chat={chat} paneShown={ctx.shown !== false} />;
}

function DetailsLabel() {
  return (
    <>
      <Info className="size-3.5 shrink-0" aria-hidden="true" />
      <span className="truncate">{msg("artifacts.info.label")}</span>
    </>
  );
}

export const detailsTab: TabView = {
  name: () => msg("artifacts.info.label"),
  Label: DetailsLabel,
  Body: DetailsBody,
};
