"use client";

import { msg } from "@/shared/lib/messages";
import * as React from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { cn } from "@/shared/lib/utils";
import { CountPill } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { ChatText, FunnelSimple, Plus, Target, WarningCircle } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { ItemListBones, ItemPage, ItemRow, MenuChoice } from "@/shared/ui/repo-item";
import { SearchField } from "@/shared/ui/search-field";
import { Segmented } from "@/shared/ui/segmented";
import { placeName } from "../lib/place-name";
import type { IssueFilters, IssuePlace, IssueSummary, Load, NewIssue } from "../types";
import { NewIssueDialog } from "./NewIssueDialog";
import { LabelName } from "@/shared/ui/item-details";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { StateIcon } from "./parts";

type Scope = IssueFilters["scope"];
const SCOPES: Scope[] = ["everyone", "assigned", "opened", "mentions"];
const STATES: Array<IssueFilters["state"]> = ["open", "closed", "all"];
const SORTS: Array<IssueFilters["sort"]> = ["updated", "newest"];

export const NO_FILTERS: IssueFilters = {
  scope: "everyone",
  state: "open",
  sort: "updated",
  repository: null,
  query: "",
};

export interface IssuesProps {
  /** In the order of the tracker. */
  issues: readonly IssueSummary[];
  /** `off`: the engine that reads the trackers does not run. */
  load: Load | "off";
  /** Some projects or trackers did not answer. */
  partial: boolean;
  places: readonly IssuePlace[];
  filters: IssueFilters;
  onFilters: (filters: IssueFilters) => void;
  openId: string | null;
  onOpen: (id: string) => void;
  /** The open issue, beside the list. */
  view: React.ReactNode;
  onRetry: () => void;
  onCreate: (issue: NewIssue) => Promise<boolean>;
  /** Set when the tracker has more issues than the list. */
  onMore?: () => void;
}

export function Issues({
  issues,
  load,
  partial,
  places,
  filters,
  onFilters,
  openId,
  onOpen,
  view,
  onRetry,
  onCreate,
  onMore,
}: IssuesProps) {
  const [creating, setCreating] = React.useState(false);
  const mayCreate = usePairedMay("POST /local/engine/v1/issues/create");
  const { scope, state, sort, repository, query } = filters;
  const change = (part: Partial<IssueFilters>) => onFilters({ ...filters, ...part });
  const open = places.filter((place) => place.canCreate);

  const choice = (selected: boolean, label: string, onSelect: () => void, key = label) => (
    <MenuChoice key={key} selected={selected} onSelect={onSelect}>
      <bdi className="truncate">{label}</bdi>
    </MenuChoice>
  );
  const narrowed = state !== "open" || repository !== null;
  const filtered = narrowed || scope !== "everyone" || query.trim() !== "";
  const toolbar = (
    <div className="flex flex-wrap items-center gap-2 px-4 pb-3">
      <Segmented
        size="sm"
        fitLabels
        label={msg("issues.title")}
        value={scope}
        onChange={(value) => change({ scope: value })}
        className={cn("w-full", !view && "md:w-[30rem]")}
        options={SCOPES.map((value) => ({ value, label: msg(`issues.${value}`) }))}
      />
      <SearchField
        value={query}
        onValueChange={(value) => change({ query: value })}
        placeholder={msg("issues.search")}
        className="min-w-40 flex-1"
      />
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label={msg("issues.filter")}
            className={cn("max-lg:size-11", !narrowed && "text-muted-foreground")}
          >
            <FunnelSimple />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-44">
          <DropdownMenuLabel>{msg("issues.state")}</DropdownMenuLabel>
          {STATES.map((value) =>
            choice(state === value, msg(`issues.filter_${value}`), () => change({ state: value })),
          )}
          {places.length > 1 && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuLabel>{msg("issues.repository")}</DropdownMenuLabel>
              {choice(!repository, msg("issues.any_repository"), () => change({ repository: null }))}
              {places.map((place) =>
                choice(
                  repository === place.id,
                  placeName(place, places),
                  () => change({ repository: place.id }),
                  place.id,
                ),
              )}
            </>
          )}
          <DropdownMenuSeparator />
          <DropdownMenuLabel>{msg("issues.sort")}</DropdownMenuLabel>
          {SORTS.map((value) =>
            choice(sort === value, msg(`issues.sort_${value}`), () => change({ sort: value })),
          )}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );

  let body: React.ReactNode;
  if (load === "loading") {
    body = <LoadingState name="issues" skeleton={<ItemListBones />} />;
  } else if (load === "failed") {
    body = (
      <EmptyState
        variant="compact"
        icon={WarningCircle}
        title={msg("issues.failed")}
        action={{ label: msg("issues.retry"), onClick: onRetry }}
      />
    );
  } else if (load === "off") {
    body = <EmptyState variant="compact" icon={Target} title={msg("issues.off")} />;
  } else if (!issues.length && !filtered) {
    body = (
      <EmptyState
        variant="compact"
        icon={Target}
        title={msg("issues.empty")}
        description={msg("issues.empty_more")}
      />
    );
  } else if (!issues.length) {
    body = (
      <EmptyState
        variant="compact"
        icon={Target}
        title={msg("issues.no_match")}
        action={{
          label: msg("issues.clear"),
          onClick: () => onFilters({ ...NO_FILTERS, sort }),
        }}
      />
    );
  } else {
    body = (
      <>
        <ul>
          {issues.map((issue) => (
            <IssueRow
              key={issue.id}
              issue={issue}
              current={issue.id === openId}
              onOpen={() => onOpen(issue.id)}
            />
          ))}
        </ul>
        {onMore && (
          <div className="flex justify-center p-3">
            <Button type="button" variant="ghost" size="sm" onClick={onMore}>
              {msg("issues.more")}
            </Button>
          </div>
        )}
      </>
    );
  }

  return (
    <>
      <ItemPage
        title={msg("issues.title")}
        action={
          load === "ready" &&
          mayCreate &&
          open.length > 0 && (
            <Button type="button" size="sm" onClick={() => setCreating(true)}>
              <Plus aria-hidden />
              {msg("issues.new")}
            </Button>
          )
        }
        toolbar={toolbar}
        view={view}
      >
        {load === "ready" && partial && (
          <p role="status" className="px-4 pb-2 text-xs text-muted-foreground">
            {msg("issues.some_failed")}
          </p>
        )}
        {body}
      </ItemPage>
      {creating && (
        <NewIssueDialog
          repositories={open}
          onClose={() => setCreating(false)}
          onCreate={onCreate}
        />
      )}
    </>
  );
}

function IssueRow({
  issue,
  current,
  onOpen,
}: {
  issue: IssueSummary;
  current: boolean;
  onOpen: () => void;
}) {
  const people = issue.assignees.join(", ");
  return (
    <ItemRow
      current={current}
      onOpen={onOpen}
      icon={<StateIcon state={issue.state} className="mt-0.5" />}
      title={issue.title}
    >
      <span className="flex min-w-0 gap-2 text-xs text-muted-foreground">
        <bdi className="truncate">
          {issue.repository} {issue.key}
        </bdi>
        <bdi className="truncate">{issue.author}</bdi>
        <span className="ms-auto shrink-0">{formatRelativeTime(issue.updatedAt)}</span>
      </span>
      <span className="flex min-w-0 items-center gap-3 text-xs text-muted-foreground">
        {people ? (
          <span className="truncate">{msg("issues.assigned_to", { people })}</span>
        ) : (
          <span>{msg("issues.no_assignees")}</span>
        )}
        {issue.labels.slice(0, 2).map((label) => (
          <LabelName key={label.name} {...label} />
        ))}
        {issue.comments > 0 && (
          <span
            className="ms-auto inline-flex shrink-0 items-center gap-1 tabular-nums"
            aria-label={msg("issues.comments", { n: issue.comments })}
          >
            <ChatText aria-hidden className="size-3.5" />
            {issue.comments}
          </span>
        )}
      </span>
    </ItemRow>
  );
}
