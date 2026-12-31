"use client";

import { msg } from "@/shared/lib/messages";
import { CaretDown, Check, GitBranch } from "@/shared/ui/icons";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";

import type { RepositoryChoice } from "../types";

const kindOf = (repository: RepositoryChoice) =>
  msg(
    repository.path === ""
      ? "nested_commit.main"
      : repository.submodule
        ? "nested_commit.submodule"
        : "nested_commit.nested",
  );

const factsOf = (repository: RepositoryChoice) =>
  [
    repository.changed > 0 && msg("nested_commit.changed", { count: repository.changed }),
    repository.ahead > 0 && msg("nested_commit.ahead", { count: repository.ahead }),
  ]
    .filter(Boolean)
    .join(" · ") || msg("nested_commit.clean");

/** Chooses the repository of the chat's folder that the Git actions work in. */
export function RepositoryPicker({
  repositories,
  chosen,
  disabled,
  onPick,
}: {
  /** The main repository first, then the nested ones. */
  repositories: readonly RepositoryChoice[];
  /** Null while the user must choose. */
  chosen: string | null;
  disabled: boolean;
  onPick: (path: string) => void;
}) {
  // Two nested repositories can have the same name, so they show their path.
  const nameOf = (path: string) =>
    path || (repositories.find((each) => each.path === path)?.name ?? "");
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild disabled={disabled}>
        <button
          type="button"
          aria-label={
            chosen === null
              ? msg("nested_commit.choose")
              : msg("nested_commit.repository_is", { name: nameOf(chosen) })
          }
          className="press flex max-w-full min-w-0 cursor-pointer items-center gap-1.5 outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-default pointer-coarse:min-h-11"
        >
          <GitBranch className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          {chosen === null ? (
            <span className="truncate">{msg("nested_commit.choose")}</span>
          ) : (
            <bdi className="truncate font-medium">{nameOf(chosen)}</bdi>
          )}
          <CaretDown className="size-3 shrink-0 text-muted-foreground" aria-hidden="true" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        className="max-h-80 w-80 max-w-[calc(100vw-2rem)] overflow-y-auto"
      >
        {repositories.map((repository) => (
          <DropdownMenuItem
            key={repository.path}
            aria-current={repository.path === chosen || undefined}
            onSelect={() => onPick(repository.path)}
          >
            <span className="min-w-0 flex-1">
              <bdi className="block truncate">{nameOf(repository.path)}</bdi>
              <span className="block text-xs text-muted-foreground">
                {`${kindOf(repository)} · ${factsOf(repository)}`}
              </span>
            </span>
            {repository.path === chosen && <Check className="size-4" aria-hidden="true" />}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
