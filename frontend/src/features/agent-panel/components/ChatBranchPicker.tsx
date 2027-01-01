"use client";

import * as React from "react";
import { Popover as PopoverPrimitive } from "radix-ui";

import { isKnownEngineChat } from "@/features/local-engine/chats";
import {
  engineBranches,
  moveEngineChat,
  switchEngineBranch,
} from "@/features/local-engine/files";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import {
  getChatBranches,
  switchChatBranch,
  type ChatBranches,
  type WorktreeBranch,
} from "@/shared/lib/api";
import { parseSourceKey } from "@/shared/lib/api-route";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
  moveByMenuKeys,
} from "@/shared/ui/compact-popover-menu";
import { Check, GitBranch, Plus } from "@/shared/ui/icons";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";
import { SearchInput } from "@/shared/ui/search-input";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import { CHIP_CLASS } from "./workspace-chip-class";

const badgeOf = (branch: WorktreeBranch) =>
  branch.current
    ? msg("agent.worktree.badge.current")
    : branch.worktree_path
      ? msg("agent.worktree.badge.worktree")
      : branch.default
        ? msg("agent.worktree.badge.default")
        : null;

/**
 * Show the branch of a local chat's folder, and switch it or make a new one. Nothing shows for a
 * folder without Git. A branch does not change while a chat works in the folder, because the agent
 * would then write its files to the other branch.
 *
 * Args:
 *   chatId: The open chat.
 *   busy: This chat's agent works now. The branch is read again when a turn ends.
 */
export function ChatBranchPicker({ chatId, busy }: { chatId: string; busy: boolean }) {
  const [state, setState] = React.useState<ChatBranches | null>(null);
  const [open, setOpen] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  // Only the newest answer counts, so a slow read does not put an old branch back.
  const maySwitch = usePairedMay("POST /local/engine/v1/git/switchBranch");
  const mayMove = usePairedMay("POST /local/engine/v1/worktrees/move");
  const latest = React.useRef(0);

  const read = React.useCallback(async () => {
    const mine = ++latest.current;
    const { source, id } = parseSourceKey(chatId);
    try {
      const found =
        source === "local" && isKnownEngineChat(id)
          ? await engineBranches(id)
          : await getChatBranches(id, source);
      if (mine === latest.current) setState(found);
    } catch {
      // A chat with no folder on this computer has no branch to show.
      if (mine === latest.current) setState(null);
    }
  }, [chatId]);

  React.useEffect(() => {
    if (!busy) void read();
  }, [busy, read]);

  if (!state?.git) return null;

  const wanted = query.trim();
  const needle = wanted.toLowerCase();
  const local = state.branches.filter((branch) => !branch.remote);
  const shown = local.filter((branch) => branch.name.toLowerCase().includes(needle));
  const exact = local.find((branch) => branch.name === wanted);
  const blocked = busy || state.busy_chats.length > 0;
  const label = state.current ?? msg("agent.branch.detached");

  const { source, id } = parseSourceKey(chatId);
  const engine = source === "local" && isKnownEngineChat(id);

  const change = async (name: string, create: boolean, worktree: string | null = null) => {
    if (saving || blocked) return;
    setSaving(true);
    setError(null);
    try {
      const next = !engine
        ? await switchChatBranch(id, name, create, source)
        : worktree
          ? await moveEngineChat(id, worktree)
          : await switchEngineBranch(id, name, create);
      // A read that started before the switch ended can hold the old branch.
      latest.current += 1;
      setState(next);
      setOpen(false);
      setQuery("");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : msg("agent.branch.switch_failed"));
    } finally {
      setSaving(false);
    }
  };
  // Git keeps a branch in one folder. An engine chat can move to that folder.
  const canPick = (branch: WorktreeBranch) =>
    !blocked && !saving && !branch.current && (branch.worktree_path ? engine && mayMove : maySwitch);

  return (
    <PopoverPrimitive.Root
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        setError(null);
        if (next) void read();
        else setQuery("");
      }}
    >
      <TooltipButton side="top" tooltip={msg("agent.branch.label")}>
        <PopoverPrimitive.Trigger asChild>
          <button
            type="button"
            aria-label={`${msg("agent.branch.label")}: ${label}`}
            className={cn(CHIP_CLASS, open && "bg-accent/60 text-foreground")}
          >
            <GitBranch className="size-3.5 shrink-0" aria-hidden="true" />
            <bdi dir={state.current ? "ltr" : undefined} className="min-w-0 max-w-48 truncate">
              {label}
            </bdi>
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
          <div className="mb-1 border-b border-border/40 p-1.5">
            <SearchInput
              size="sm"
              autoFocus
              value={query}
              onClear={() => setQuery("")}
              onChange={(event) => {
                setQuery(event.target.value);
                setError(null);
              }}
              onKeyDown={(event) => {
                // Enter that ends an IME word, or that has a modifier, is not a choice.
                if (event.key !== "Enter" || event.nativeEvent.isComposing || event.keyCode === 229)
                  return;
                if (event.ctrlKey || event.shiftKey || event.altKey || event.metaKey) return;
                event.preventDefault();
                // Enter never makes a branch: a typing error would make a wrong one.
                const first = exact ?? shown[0];
                if (needle && first && canPick(first)) void change(first.name, false, first.worktree_path);
              }}
              placeholder={msg("agent.branch.search")}
              aria-label={msg("agent.branch.search")}
            />
          </div>
          {blocked && (
            <p role="status" className="px-2.5 py-1.5 text-xs text-muted-foreground">
              {msg("agent.branch.wait")}
            </p>
          )}
          <div className="max-h-64 overflow-y-auto edge-fade-y">
            {shown.map((branch) => {
              const badge = badgeOf(branch);
              return (
                <button
                  key={branch.name}
                  type="button"
                  aria-current={branch.current || undefined}
                  disabled={!canPick(branch)}
                  onClick={() => void change(branch.name, false, branch.worktree_path)}
                  className={cn(COMPACT_POPOVER_ITEM_CLASS, "disabled:cursor-default")}
                >
                  <GitBranch className={COMPACT_POPOVER_ICON_CLASS} />
                  <span className="min-w-0 flex-1 truncate font-mono text-[0.6875rem]" dir="ltr">
                    {branch.name}
                  </span>
                  {badge && (
                    <span className="shrink-0 text-[0.625rem] text-muted-foreground">{badge}</span>
                  )}
                  {branch.current && (
                    <Check className="size-3.5 shrink-0 text-foreground" aria-hidden="true" />
                  )}
                </button>
              );
            })}
            {shown.length === 0 && !wanted && (
              <div role="status" className="px-2.5 py-2 text-sm text-muted-foreground">
                {msg("app.shell.search.no_matches")}
              </div>
            )}
          </div>
          {wanted && !exact && (
            <button
              type="button"
              disabled={blocked || saving || !maySwitch}
              onClick={() => void change(wanted, true)}
              className={cn(COMPACT_POPOVER_ITEM_CLASS, "disabled:cursor-default")}
            >
              {saving ? (
                <Spinner
                  name="chat-branch"
                  idle={<Plus className={COMPACT_POPOVER_ICON_CLASS} />}
                  size="xs"
                />
              ) : (
                <Plus className={COMPACT_POPOVER_ICON_CLASS} />
              )}
              <span className="min-w-0 flex-1 truncate">
                {/* The isolate keeps the branch name in one piece in a right-to-left sentence. */}
                {formatMsg("agent.branch.create", { branch: `\u2066${wanted}\u2069` })}
              </span>
            </button>
          )}
          {error && (
            <p role="alert" className="px-2.5 py-2 text-xs break-words text-destructive">
              {error}
            </p>
          )}
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
}
