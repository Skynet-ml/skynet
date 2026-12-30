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
import type { IssueActions, IssueDetail, IssueSummary, LinkedChat, Load } from "../types";
import { IssueView } from "./IssueView";
import { NewIssueDialog } from "./NewIssueDialog";
import { LabelName, StateIcon } from "./parts";

type Scope = "everyone" | "assigned" | "opened" | "mentions";
type StateFilter = "open" | "closed" | "all";
type Sort = "updated" | "newest";
const SCOPES: Scope[] = ["everyone", "assigned", "opened", "mentions"];
const STATES: StateFilter[] = ["open", "closed", "all"];
const SORTS: Sort[] = ["updated", "newest"];

const inScope = (issue: IssueSummary, scope: Scope) =>
  ({
    everyone: true,
    assigned: issue.assignedToMe,
    opened: issue.openedByMe,
    mentions: issue.mentionsMe,
  })[scope];

export interface IssuesProps {
  issues: IssueSummary[];
  load: Load;
  /** The places that can get a new issue. */
  repositories: string[];
  openId: string | null;
  onOpen: (id: string | null) => void;
  /** The open issue; null while it loads. */
  detail: IssueDetail | null;
  detailLoad: Load;
  /** The chats that the user can link. */
  chats: LinkedChat[];
  actions: IssueActions;
  /** Set when the tracker has more issues than the list. */
  onMore?: () => void;
}

export function Issues({
  issues,
  load,
  repositories,
  openId,
  onOpen,
  detail,
  detailLoad,
  chats,
  actions,
  onMore,
}: IssuesProps) {
  const [scope, setScope] = React.useState<Scope>("everyone");
  const [state, setState] = React.useState<StateFilter>("open");
  const [sort, setSort] = React.useState<Sort>("updated");
  const [repository, setRepository] = React.useState<string | null>(null);
  const [query, setQuery] = React.useState("");
  const [creating, setCreating] = React.useState(false);

  const current = issues.find((issue) => issue.id === openId);
  const needle = query.trim().toLowerCase();
  const time = sort === "updated" ? "updatedAt" : "createdAt";
  const shown = issues
    .filter(
      (issue) =>
        (state === "all" || issue.state.category === state) &&
        (!repository || issue.repository === repository) &&
        inScope(issue, scope) &&
        [
          issue.title,
          issue.repository,
          issue.key,
          issue.author,
          ...issue.assignees,
          ...issue.labels.map((label) => label.name),
        ]
          .join(" ")
          .toLowerCase()
          .includes(needle),
    )
    .sort((a, b) => b[time].localeCompare(a[time]));

  const choice = (selected: boolean, label: string, onSelect: () => void) => (
    <MenuChoice key={label} selected={selected} onSelect={onSelect}>
      <bdi className="truncate">{label}</bdi>
    </MenuChoice>
  );
  const narrowed = state !== "open" || repository !== null;
  const toolbar = (
    <div className="flex flex-wrap items-center gap-2 px-4 pb-3">
      <Segmented
        size="sm"
        fitLabels
        label={msg("issues.title")}
        value={scope}
        onChange={setScope}
        className={cn("w-full", !current && "md:w-[30rem]")}
        options={SCOPES.map((value) => ({ value, label: msg(`issues.${value}`) }))}
      />
      <SearchField
        value={query}
        onValueChange={setQuery}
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
            choice(state === value, msg(`issues.filter_${value}`), () => setState(value)),
          )}
          {repositories.length > 1 && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuLabel>{msg("issues.repository")}</DropdownMenuLabel>
              {choice(!repository, msg("issues.any_repository"), () => setRepository(null))}
              {repositories.map((name) =>
                choice(repository === name, name, () => setRepository(name)),
              )}
            </>
          )}
          <DropdownMenuSeparator />
          <DropdownMenuLabel>{msg("issues.sort")}</DropdownMenuLabel>
          {SORTS.map((value) =>
            choice(sort === value, msg(`issues.sort_${value}`), () => setSort(value)),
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
        action={{ label: msg("issues.retry"), onClick: actions.reload }}
      />
    );
  } else if (!issues.length) {
    body = (
      <EmptyState
        variant="compact"
        icon={Target}
        title={msg("issues.empty")}
        description={msg("issues.empty_more")}
      />
    );
  } else if (!shown.length) {
    body = (
      <EmptyState
        variant="compact"
        icon={Target}
        title={msg("issues.no_match")}
        action={{
          label: msg("issues.clear"),
          onClick: () => {
            setQuery("");
            setState("open");
            setRepository(null);
            setScope("everyone");
          },
        }}
      />
    );
  } else {
    body = (
      <>
        <ul>
          {shown.map((issue) => (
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
          repositories.length > 0 && (
            <Button type="button" size="sm" onClick={() => setCreating(true)}>
              <Plus aria-hidden />
              {msg("issues.new")}
            </Button>
          )
        }
        toolbar={toolbar}
        view={
          current && (
            <IssueView
              key={current.id}
              issue={current}
              detail={detail}
              load={detailLoad}
              chats={chats}
              actions={actions}
              onBack={() => onOpen(null)}
            />
          )
        }
      >
        {body}
      </ItemPage>
      {creating && (
        <NewIssueDialog
          repositories={repositories}
          onClose={() => setCreating(false)}
          onCreate={actions.create}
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
