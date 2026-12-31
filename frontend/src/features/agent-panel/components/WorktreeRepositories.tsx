"use client";

import * as React from "react";
import { Popover as PopoverPrimitive } from "radix-ui";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { ProjectRepository } from "@/features/local-engine/types";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
  moveByMenuKeys,
} from "@/shared/ui/compact-popover-menu";
import { Check, GitFork } from "@/shared/ui/icons";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";
import { SearchInput } from "@/shared/ui/search-input";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import type { ChatWorkspace } from "../lib/chat-workspace";
import { rememberRepositories } from "../lib/worktrees";
import { CHIP_CLASS } from "./workspace-chip-class";

/** Without a choice the engine takes all repositories up to this count, and none above it. */
const TAKES_ALL_UP_TO = 8;
const SEARCH_FROM = 8;

function choiceLabel(selected: number, all: number, chosen: boolean): string {
  if (!chosen && all > TAKES_ALL_UP_TO) return msg("agent.worktree.repositories.choose");
  if (selected === 0) return msg("agent.worktree.repositories.none");
  if (selected === 1) return msg("agent.worktree.repositories.one");
  if (selected === all) return msg("agent.worktree.repositories.all");
  return formatMsg("agent.worktree.repositories.count", { count: selected });
}

/** Which of the project's other repositories a new worktree gets too. Nothing when the project has none. */
export function WorktreeRepositories({
  project,
  value,
  onChange,
}: {
  project: string;
  value: ChatWorkspace;
  onChange: (workspace: ChatWorkspace) => void;
}) {
  const [open, setOpen] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const read = React.useCallback(
    () => engineCall<readonly ProjectRepository[]>("projects", "repositories", project),
    [project],
  );
  const { data, reload } = useEngineRead(read);
  // A repository without a commit has nothing to check out.
  const all = data?.filter(({ state, hasCommits }) => state === "git" && hasCommits);
  const chosen = value.worktreeRepositories;
  const stale = all && chosen?.some((path) => !all.some((entry) => entry.path === path));
  React.useEffect(() => {
    // The engine refuses a repository that the project does not have any more.
    if (stale)
      onChange({
        ...value,
        worktreeRepositories: chosen?.filter((path) => all?.some((entry) => entry.path === path)),
      });
  });
  if (!all?.length) return null;

  const takesAll = !chosen && all.length <= TAKES_ALL_UP_TO;
  const isOn = (path: string) => (chosen ? chosen.includes(path) : takesAll);
  const selected = all.filter(({ path }) => isOn(path)).length;
  const label = choiceLabel(selected, all.length, chosen !== undefined);
  const choose = (paths: string[]) => {
    rememberRepositories(project, paths);
    onChange({ ...value, worktreeRepositories: paths });
  };
  const toggle = (path: string) =>
    choose(all.filter((entry) => (entry.path === path) !== isOn(entry.path)).map((entry) => entry.path));
  const needle = query.trim().toLowerCase();
  const shown = all.filter(({ name, path }) => `${name} ${path}`.toLowerCase().includes(needle));
  return (
    <PopoverPrimitive.Root
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) void reload();
        else setQuery("");
      }}
    >
      <TooltipButton side="top" tooltip={msg("agent.worktree.repositories.label")}>
        <PopoverPrimitive.Trigger asChild>
          <button
            type="button"
            aria-label={`${msg("agent.worktree.repositories.label")}: ${label}`}
            className={cn(CHIP_CLASS, open && "bg-accent/60 text-foreground")}
          >
            <GitFork className="size-3.5 shrink-0" aria-hidden="true" />
            <span className="min-w-0 max-w-40 truncate">{label}</span>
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
          <p className="px-2.5 py-2 text-xs text-pretty text-muted-foreground">
            {msg("agent.worktree.repositories.hint")}
          </p>
          {all.length > SEARCH_FROM && (
            <div className="mb-1 border-b border-border/40 p-1.5">
              <SearchInput
                size="sm"
                autoFocus
                onClear={() => setQuery("")}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder={msg("shared.excel_filter.search_placeholder")}
                aria-label={msg("shared.excel_filter.search_placeholder")}
              />
            </div>
          )}
          <div className="max-h-64 overflow-y-auto edge-fade-y">
            {shown.map(({ name, path }) => (
              <button
                key={path}
                type="button"
                role="checkbox"
                aria-checked={isOn(path)}
                onClick={() => toggle(path)}
                className={COMPACT_POPOVER_ITEM_CLASS}
              >
                <GitFork className={COMPACT_POPOVER_ICON_CLASS} />
                <span className="min-w-0 flex-1">
                  <bdi className="block truncate text-start">{name}</bdi>
                  <bdi className="block truncate text-start text-xs text-muted-foreground" dir="ltr">
                    {path}
                  </bdi>
                </span>
                {isOn(path) && <Check className="size-3.5 shrink-0 text-foreground" aria-hidden="true" />}
              </button>
            ))}
            {shown.length === 0 && (
              <div role="status" className="px-2.5 py-2 text-sm text-muted-foreground">
                {msg("app.shell.search.no_matches")}
              </div>
            )}
          </div>
          <div className="mt-1 border-t border-border/40 pt-1">
            <button
              type="button"
              disabled={selected === all.length}
              onClick={() => choose(all.map(({ path }) => path))}
              className={cn(COMPACT_POPOVER_ITEM_CLASS, "disabled:opacity-50")}
            >
              {msg("agent.worktree.repositories.select_all")}
            </button>
            <button
              type="button"
              disabled={chosen !== undefined && selected === 0}
              onClick={() => choose([])}
              className={cn(COMPACT_POPOVER_ITEM_CLASS, "disabled:opacity-50")}
            >
              {msg("agent.worktree.repositories.select_none")}
            </button>
          </div>
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
}
