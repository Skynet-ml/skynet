"use client";

import * as React from "react";
import { Popover as PopoverPrimitive } from "radix-ui";

import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
  moveByMenuKeys,
} from "@/shared/ui/compact-popover-menu";
import {
  Check,
  ClockCounterClockwise,
  Folder,
  FolderPlus,
  Folders,
  GitBranch,
  GitPullRequest,
  type Icon,
} from "@/shared/ui/icons";
import { showsControl } from "@/shared/ui/agent/composer-keys";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";
import { Switch } from "@/shared/ui/primitives/switch";
import { SearchInput } from "@/shared/ui/search-input";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { useEngineOn } from "@/features/devices";
import { CommandKey } from "@/shared/hooks/use-command-key";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import type { WorktreeBranch } from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { pullReference } from "@/shared/lib/pull-links";
import { cn } from "@/shared/lib/utils";

import { projectOf, type ChatWorkspace } from "../lib/chat-workspace";
import {
  folderName,
  inWorktree,
  newWorktree,
  startsFromRemote,
  type PreviousWorktree,
  type WorktreeSetup,
} from "../lib/worktrees";
import { PullRequestCheckoutDialog } from "./PullRequestCheckoutDialog";
import { CHIP_CLASS } from "./workspace-chip-class";
import { WorktreeRepositories } from "./WorktreeRepositories";

const SEARCH_FROM = 8;

/** The worktree choice of a chat in a local Git folder. */
export interface WorktreeChoice {
  /** Null while it loads, or when this server has no worktrees. */
  setup: WorktreeSetup | null;
  previous: PreviousWorktree | null;
  /** The chat has its first message, so the choice is fixed. */
  started: boolean;
  /** Read the branches again; Git can change outside the app. */
  onRefresh: () => void;
}

/** Where a local chat works: a menu before the first message, and a plain label after it. */
export function WorktreeControls({
  value,
  onChange,
  setup,
  previous,
  started,
  onRefresh,
}: WorktreeChoice & {
  value: ChatWorkspace;
  onChange: (workspace: ChatWorkspace) => void;
}) {
  const engineOn = useEngineOn();
  const mayPull = usePairedMay("POST /local/engine/v1/pullRequests/prepare");
  // What the user typed so far; null while the dialog is closed.
  const [pull, setPull] = React.useState<string | null>(null);
  if (started) return value.envMode === "worktree" ? <LockedWorktree value={value} /> : null;
  if (!setup?.options.git) return null;
  const fresh = value.envMode === "worktree" && !value.worktreePath;
  const onPull = engineOn && mayPull && value.path ? setPull : undefined;
  return (
    <>
      <EnvModeMenu
        value={value}
        onChange={onChange}
        setup={setup}
        previous={previous}
        onRefresh={onRefresh}
        onPull={onPull}
      />
      {fresh && (
        <BaseBranchMenu
          value={value}
          onChange={onChange}
          branches={setup.options.branches}
          onRefresh={onRefresh}
          onPull={onPull}
        />
      )}
      {pull !== null && value.path && (
        <PullRequestCheckoutDialog
          value={value}
          folder={value.path}
          start={pull}
          onChange={(next) => {
            onChange(next);
            onRefresh();
          }}
          onClose={() => setPull(null)}
        />
      )}
      {fresh && value.path && (
        <WorktreeRepositories key={value.path} project={value.path} value={value} onChange={onChange} />
      )}
    </>
  );
}

/** The worktree of a started chat. Its folder is known only after the server makes it. */
function LockedWorktree({ value }: { value: ChatWorkspace }) {
  const path = value.worktreePath;
  const label = (
    <span className="inline-flex h-9 min-w-0 shrink items-center gap-1.5 px-2 text-xs text-muted-foreground md:h-auto">
      <Folders className="size-3.5 shrink-0" aria-hidden="true" />
      {path ? (
        <bdi className="min-w-0 max-w-40 truncate" dir="ltr">
          {folderName(path)}
        </bdi>
      ) : (
        msg("agent.worktree.new")
      )}
    </span>
  );
  if (!path) return label;
  return (
    <TooltipButton side="top" tooltip={<bdi dir="ltr">{path}</bdi>}>
      {label}
    </TooltipButton>
  );
}

function EnvModeMenu({
  value,
  onChange,
  setup,
  previous,
  onRefresh,
  onPull,
}: {
  value: ChatWorkspace;
  onChange: (workspace: ChatWorkspace) => void;
  setup: WorktreeSetup;
  previous: PreviousWorktree | null;
  onRefresh: () => void;
  /** Missing when the engine is off. */
  onPull?: (typed: string) => void;
}) {
  const [open, setOpen] = React.useState(false);
  const trigger = React.useRef<HTMLButtonElement>(null);
  const shows = () => trigger.current !== null && showsControl(trigger.current);
  const change = (next: boolean) => {
    setOpen(next);
    if (next) onRefresh();
  };
  const chosen = value.worktreePath ?? null;
  // As in T3, a chosen worktree becomes the current place, and "previous" offers only another one.
  const mode = value.envMode === "worktree" && !chosen ? "new" : "local";
  const PlaceIcon = chosen ? Folders : Folder;
  const TriggerIcon = mode === "new" ? FolderPlus : PlaceIcon;
  const place = msg(chosen ? "agent.worktree.current_worktree" : "agent.worktree.current_checkout");
  const name = mode === "new" ? msg("agent.worktree.new") : place;
  const item = (
    kind: typeof mode | "previous",
    ItemIcon: Icon,
    label: string,
    next: () => ChatWorkspace,
    detail?: string,
  ) => (
    <button
      type="button"
      aria-current={mode === kind || undefined}
      onClick={() => {
        setOpen(false);
        if (mode !== kind) onChange(next());
      }}
      className={COMPACT_POPOVER_ITEM_CLASS}
    >
      <ItemIcon className={COMPACT_POPOVER_ICON_CLASS} />
      <span className="min-w-0 flex-1">
        <span className="block truncate">{label}</span>
        {detail && (
          <bdi className="block truncate text-start text-xs text-muted-foreground" dir="ltr">
            {detail}
          </bdi>
        )}
      </span>
      {mode === kind && <Check className="size-3.5 shrink-0 text-foreground" aria-hidden="true" />}
    </button>
  );
  return (
    <PopoverPrimitive.Root open={open} onOpenChange={change}>
      <CommandKey command="composer.workspace" run={() => (shows() ? change(true) : false)} />
      <CommandKey
        command="composer.previousWorktree"
        run={() => (previous && shows() ? onChange(inWorktree(value, previous)) : false)}
      />
      <TooltipButton
        side="top"
        tooltip={chosen ? <bdi dir="ltr">{chosen}</bdi> : msg("agent.worktree.menu_label")}
      >
        <PopoverPrimitive.Trigger asChild>
          <button
            ref={trigger}
            type="button"
            aria-label={`${msg("agent.worktree.menu_label")}: ${name}`}
            className={cn(CHIP_CLASS, open && "bg-accent/60 text-foreground")}
          >
            <TriggerIcon className="size-3.5 shrink-0" aria-hidden="true" />
            <span className="min-w-0 max-w-40 truncate">{name}</span>
          </button>
        </PopoverPrimitive.Trigger>
      </TooltipButton>
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          onKeyDown={moveByMenuKeys}
          align="start"
          side="top"
          sideOffset={6}
          collisionPadding={8}
          className={cn(COMPACT_POPOVER_PANEL_CLASS, "min-w-56 max-w-[min(18rem,90vw)]")}
        >
          <SlidingHighlight />
          <div className="px-2.5 pb-1 pt-2 text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground">
            {msg("agent.worktree.menu_label")}
          </div>
          {item("local", PlaceIcon, place, () => ({
            ...projectOf(value),
            envMode: "local",
          }))}
          {item("new", FolderPlus, msg("agent.worktree.new"), () => newWorktree(value, setup))}
          {previous &&
            item(
              "previous",
              ClockCounterClockwise,
              msg("agent.worktree.previous"),
              () => inWorktree(value, previous),
              previous.branch ?? folderName(previous.path),
            )}
          {onPull && (
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                onPull("");
              }}
              className={COMPACT_POPOVER_ITEM_CLASS}
            >
              <GitPullRequest className={COMPACT_POPOVER_ICON_CLASS} />
              {msg("agent.worktree.pull.menu")}
            </button>
          )}
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
}

function branchBadge(branch: WorktreeBranch): string | null {
  if (branch.current) return msg("agent.worktree.badge.current");
  if (branch.worktree_path) return msg("agent.worktree.badge.worktree");
  return branch.default ? msg("agent.worktree.badge.default") : null;
}

/** The branch that a new worktree starts from. */
function BaseBranchMenu({
  value,
  onChange,
  branches,
  onRefresh,
  onPull,
}: {
  value: ChatWorkspace;
  onChange: (workspace: ChatWorkspace) => void;
  branches: readonly WorktreeBranch[];
  onRefresh: () => void;
  /** Missing when the engine is off. */
  onPull?: (typed: string) => void;
}) {
  const [open, setOpen] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const originId = React.useId();
  const base = value.worktreeBase;
  const label = !base
    ? msg("agent.worktree.choose_branch")
    : formatMsg(
        startsFromRemote(value, branches)
          ? "agent.worktree.from_remote"
          : "agent.worktree.from",
        // The isolate keeps the branch name in one piece in a right-to-left sentence.
        { branch: `\u2066${base}\u2069` },
      );
  const needle = query.trim().toLowerCase();
  const shown = needle
    ? branches.filter((branch) => branch.name.toLowerCase().includes(needle))
    : branches;
  const reference = onPull ? pullReference(query) : null;
  const openPull = () => {
    setOpen(false);
    setQuery("");
    onPull?.(query.trim());
  };
  const pick = (name: string) => {
    setOpen(false);
    setQuery("");
    if (name !== base) onChange({ ...value, worktreeBase: name });
  };
  return (
    <PopoverPrimitive.Root
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) onRefresh();
        else setQuery("");
      }}
    >
      <TooltipButton side="top" tooltip={msg("agent.worktree.base_label")}>
        <PopoverPrimitive.Trigger asChild>
          <button
            type="button"
            aria-label={`${msg("agent.worktree.base_label")}: ${label}`}
            className={cn(CHIP_CLASS, open && "bg-accent/60 text-foreground")}
          >
            <GitBranch className="size-3.5 shrink-0" aria-hidden="true" />
            <span className="min-w-0 max-w-48 truncate">{label}</span>
          </button>
        </PopoverPrimitive.Trigger>
      </TooltipButton>
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          onKeyDown={moveByMenuKeys}
          align="start"
          side="top"
          sideOffset={6}
          collisionPadding={8}
          className={cn(COMPACT_POPOVER_PANEL_CLASS, "min-w-56 max-w-[min(20rem,90vw)]")}
        >
          <SlidingHighlight />
          {(onPull || branches.length > SEARCH_FROM) && (
            <div className="mb-1 border-b border-border/40 p-1.5">
              <SearchInput
                size="sm"
                onClear={() => setQuery("")}
                autoFocus
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                onKeyDown={(event) => {
                  // Enter that ends an IME word, or that has a modifier, is not a choice.
                  if (event.key !== "Enter" || event.nativeEvent.isComposing || event.keyCode === 229)
                    return;
                  if (event.ctrlKey || event.shiftKey || event.altKey || event.metaKey) return;
                  event.preventDefault();
                  if (needle && shown[0]) pick(shown[0].name);
                  else if (reference) openPull();
                }}
                placeholder={msg("shared.excel_filter.search_placeholder")}
                aria-label={msg("shared.excel_filter.search_placeholder")}
              />
            </div>
          )}
          <div className="max-h-64 overflow-y-auto edge-fade-y">
            {reference && (
              <button type="button" onClick={openPull} className={COMPACT_POPOVER_ITEM_CLASS}>
                <GitPullRequest className={COMPACT_POPOVER_ICON_CLASS} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate">{msg("agent.worktree.pull.menu")}</span>
                  <bdi className="block truncate text-start text-xs text-muted-foreground" dir="ltr">
                    {query.trim()}
                  </bdi>
                </span>
              </button>
            )}
            {shown.map((branch) => {
              const current = branch.name === base;
              const badge = branchBadge(branch);
              return (
                <button
                  key={`${branch.remote}:${branch.name}`}
                  type="button"
                  aria-current={current || undefined}
                  onClick={() => pick(branch.name)}
                  className={COMPACT_POPOVER_ITEM_CLASS}
                >
                  <GitBranch className={COMPACT_POPOVER_ICON_CLASS} />
                  <span className="min-w-0 flex-1 truncate font-mono text-[0.6875rem]" dir="ltr">
                    {branch.name}
                  </span>
                  {badge && (
                    <span className="shrink-0 text-[0.625rem] text-muted-foreground">{badge}</span>
                  )}
                  {current && (
                    <Check className="size-3.5 shrink-0 text-foreground" aria-hidden="true" />
                  )}
                </button>
              );
            })}
            {shown.length === 0 && !reference && (
              <div role="status" className="px-2.5 py-2 text-sm text-muted-foreground">
                {msg("app.shell.search.no_matches")}
              </div>
            )}
          </div>
          <div className="mt-1 flex items-center justify-between gap-3 border-t border-border/40 px-2.5 py-2 text-xs">
            <span id={originId}>{msg("agent.worktree.from_origin")}</span>
            <Switch
              aria-labelledby={originId}
              checked={value.worktreeFromOrigin ?? false}
              onCheckedChange={(on) => onChange({ ...value, worktreeFromOrigin: on })}
            />
          </div>
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
}
