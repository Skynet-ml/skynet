"use client";

import * as React from "react";

import { Counts } from "@/features/submit/diff";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CountPill } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { FunnelSimple, GitPullRequest, WarningCircle } from "@/shared/ui/icons";
import { LabelName } from "@/shared/ui/item-details";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Bone } from "@/shared/ui/skeleton";
import { SearchField } from "@/shared/ui/search-field";
import { Segmented } from "@/shared/ui/segmented";
import { ItemListBones, ItemPage, ItemRow, Mark, MenuChoice } from "@/shared/ui/repo-item";
import { useHostFilters } from "../hooks/use-host-filters";
import { text } from "../text";
import { FIRST_CHOICE, SCOPES, SORTS, STATES, type ListChoice } from "../lib/saved-views";
import type { Load, PullSummary } from "../types";
import { CHECKS_TONE, REVIEW_TONE, StateIcon, stateName } from "./parts";
import { SavedViews } from "./SavedViews";

const inScope = (pull: PullSummary, scope: ListChoice["scope"]) =>
  scope === "all" || (scope === "mine" ? pull.mine : pull.reviewRequested);

const ready = (pull: PullSummary) =>
  Number(pull.checks === "passing" || pull.checks === "none") +
  Number(pull.review === "approved") +
  Number(pull.mergeability === "mergeable") -
  Number(pull.isDraft);
const ORDER: Record<ListChoice["sort"], (a: PullSummary, b: PullSummary) => number> = {
  updated: (a, b) => b.updatedAt.localeCompare(a.updatedAt),
  ready: (a, b) => ready(b) - ready(a),
  small: (a, b) => a.additions + a.deletions - (b.additions + b.deletions),
};

export interface PullRequestsProps {
  pulls: readonly PullSummary[];
  /** `off`: the engine that reads the hosts does not run. */
  load: Load | "off";
  openId: string | null;
  onOpen: (id: string) => void;
  onRetry: () => void;
  /** The open pull request. */
  view: React.ReactNode;
}

export function PullRequests({
  pulls,
  load,
  openId,
  onOpen,
  onRetry,
  view,
}: PullRequestsProps) {
  const [filters, setFilters] = React.useState<ListChoice>(FIRST_CHOICE);
  const { scope, state, sort, query, labels, authors } = filters;
  const [menuOpen, setMenuOpen] = React.useState(false);
  const [authorQuery, setAuthorQuery] = React.useState("");
  const host = useHostFilters(menuOpen, authorQuery);
  const change = (next: Partial<ListChoice>) => setFilters((last) => ({ ...last, ...next }));

  const needle = query.trim().toLowerCase();
  const inState = pulls.filter(
    (pull) =>
      pull.state === state &&
      labels.every((name) => pull.labels.some((label) => label.name === name)) &&
      (!authors.length || authors.includes(pull.author)),
  );
  // A chosen label stays in the menu when no pull request has it any more.
  const known = new Map(labels.map((name) => [name, null as string | null]));
  for (const label of host.labels) known.set(label.name, label.color);
  for (const pull of pulls) for (const label of pull.labels) known.set(label.name, label.color);
  const authorNeedle = authorQuery.trim().toLowerCase();
  const people = [...new Set([...authors, ...pulls.map((pull) => pull.author), ...host.authors])]
    .filter((name) => name && name.toLowerCase().includes(authorNeedle))
    .sort((a, b) => a.localeCompare(b));
  const shown = inState
    .filter(
      (pull) =>
        inScope(pull, scope) &&
        `${pull.title} ${pull.repository} #${pull.number} ${pull.author} ${pull.headBranch}`
          .toLowerCase()
          .includes(needle),
    )
    .sort(ORDER[sort]);

  const choice = (selected: boolean, label: string, onSelect: () => void) => (
    <MenuChoice key={label} selected={selected} onSelect={onSelect}>
      {label}
    </MenuChoice>
  );
  const toolbar = (
    <div className="flex flex-wrap items-center gap-2 px-4 pb-3">
      <Segmented
        size="sm"
        fitLabels
        label={text("title")}
        value={scope}
        onChange={(next) => change({ scope: next })}
        className={cn("w-full", !openId && "md:w-96")}
        options={SCOPES.map((value) => ({
          value,
          label: text(value),
          trailing: load === "ready" && (
            <CountPill>{inState.filter((pull) => inScope(pull, value)).length}</CountPill>
          ),
        }))}
      />
      <SearchField
        value={query}
        onValueChange={(next) => change({ query: next })}
        placeholder={text("search")}
        className="min-w-40 flex-1"
      />
      <DropdownMenu
        open={menuOpen}
        onOpenChange={(next) => {
          setMenuOpen(next);
          setAuthorQuery("");
        }}
      >
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label={text("filter")}
            className={cn(
              "max-lg:size-11",
              state === "open" && !labels.length && !authors.length && "text-muted-foreground",
            )}
          >
            <FunnelSimple />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="max-h-96 max-w-72 min-w-56">
          <DropdownMenuLabel>{text("state")}</DropdownMenuLabel>
          {STATES.map((value) =>
            choice(state === value, text(`state_${value}`), () => change({ state: value })),
          )}
          <DropdownMenuSeparator />
          <DropdownMenuLabel>{text("sort")}</DropdownMenuLabel>
          {SORTS.map((value) =>
            choice(sort === value, text(`sort_${value}`), () => change({ sort: value })),
          )}
          {known.size > 0 && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuLabel>{msg("issues.labels")}</DropdownMenuLabel>
              {[...known]
                .sort(([a], [b]) => a.localeCompare(b))
                .map(([name, color]) => {
                  const on = labels.includes(name);
                  return (
                    <MenuChoice
                      key={name}
                      many
                      selected={on}
                      onSelect={() =>
                        change({
                          labels: on ? labels.filter((one) => one !== name) : [...labels, name],
                        })
                      }
                    >
                      <LabelName name={name} color={color} />
                    </MenuChoice>
                  );
                })}
            </>
          )}
          <DropdownMenuSeparator />
          <DropdownMenuLabel>{text("authors")}</DropdownMenuLabel>
          {/* The menu moves to an item by its first letter, so the letters stay in the field. */}
          <div
            className="px-1 pb-1"
            onKeyDown={(event) => event.key.length === 1 && event.stopPropagation()}
          >
            <SearchField
              value={authorQuery}
              onValueChange={setAuthorQuery}
              placeholder={text("search_people")}
            />
          </div>
          {people.map((name) => {
            const on = authors.includes(name);
            return (
              <MenuChoice
                key={name}
                many
                selected={on}
                onSelect={() =>
                  change({ authors: on ? authors.filter((one) => one !== name) : [...authors, name] })
                }
              >
                <bdi className="truncate">{name}</bdi>
              </MenuChoice>
            );
          })}
          {host.state === "loading" && !people.length && (
            <LoadingState
              name="pull-request-authors"
              skeleton={<Bone className="mx-2 my-2 h-4 w-32" />}
            />
          )}
          {host.state === "failed" && (
            <p className="px-2 py-1.5 text-xs text-muted-foreground">{text("authors_failed")}</p>
          )}
          {host.state === "ready" && !people.length && (
            <p className="px-2 py-1.5 text-xs text-muted-foreground">{text("no_people")}</p>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      <SavedViews choice={filters} onChoice={setFilters} />
    </div>
  );

  let body: React.ReactNode;
  if (load === "loading") {
    body = <LoadingState name="pull-requests" skeleton={<ItemListBones />} />;
  } else if (load === "off") {
    body = <EmptyState variant="compact" icon={GitPullRequest} title={text("off")} />;
  } else if (load === "failed") {
    body = (
      <EmptyState
        variant="compact"
        icon={WarningCircle}
        title={text("failed")}
        action={{ label: text("retry"), onClick: onRetry }}
      />
    );
  } else if (!shown.length) {
    const filtered = Boolean(needle) || state !== "open" || labels.length > 0 || authors.length > 0;
    body = (
      <EmptyState
        variant="compact"
        icon={GitPullRequest}
        title={text(
          filtered ? "no_match" : scope === "reviewing" && pulls.length ? "empty_review" : "empty",
        )}
        description={filtered || pulls.length ? undefined : text("empty_more")}
        action={
          filtered
            ? {
                label: text("clear"),
                onClick: () => change({ query: "", state: "open", labels: [], authors: [] }),
              }
            : undefined
        }
      />
    );
  } else {
    body = <PullRows pulls={shown} openId={openId} onOpen={onOpen} />;
  }

  return (
    <ItemPage title={text("title")} toolbar={toolbar} view={view}>
      {body}
    </ItemPage>
  );
}

/** The one thing an open pull request waits on, the most urgent first. */
function WaitsOn({ pull }: { pull: PullSummary }) {
  if (pull.state !== "open") return <span>{stateName(pull)}</span>;
  if (pull.checks === "failing")
    return <Mark tone={CHECKS_TONE.failing}>{text("checks_failing")}</Mark>;
  if (pull.mergeability === "conflicting")
    return <Mark tone="failed">{text("conflict", { base: pull.baseBranch })}</Mark>;
  if (pull.review === "changes-requested")
    return <Mark tone={REVIEW_TONE["changes-requested"]}>{text("review_changes-requested")}</Mark>;
  if (pull.isDraft) return <span>{stateName(pull)}</span>;
  if (pull.reviewRequested) return <Mark tone="pending">{text("your_review")}</Mark>;
  if (pull.checks === "pending")
    return <Mark tone={CHECKS_TONE.pending}>{text("checks_pending")}</Mark>;
  if (pull.review !== "approved")
    return <Mark tone={REVIEW_TONE[pull.review]}>{text(`review_${pull.review}`)}</Mark>;
  return <Mark tone="success">{text("sort_ready")}</Mark>;
}

function PullRows({
  pulls,
  openId,
  onOpen,
}: {
  pulls: PullSummary[];
  openId: string | null;
  onOpen: (id: string) => void;
}) {
  return (
    <ul>
      {pulls.map((pull) => (
        <ItemRow
          key={pull.id}
          current={pull.id === openId}
          onOpen={() => onOpen(pull.id)}
          icon={<StateIcon pull={pull} className="mt-0.5" />}
          title={pull.title}
        >
          <span className="flex min-w-0 gap-2 text-xs text-muted-foreground">
            <bdi className="truncate">
              {pull.repository} #{pull.number}
            </bdi>
            <bdi className="truncate">{pull.author}</bdi>
            <span className="ms-auto shrink-0">{formatRelativeTime(pull.updatedAt)}</span>
          </span>
          <span className="flex min-w-0 items-center gap-3 text-xs text-muted-foreground">
            <WaitsOn pull={pull} />
            {pull.stack && <span className="shrink-0">{text("stack_place", { ...pull.stack })}</span>}
            {pull.labels.length > 0 && (
              <span className="flex min-w-0 gap-2 overflow-hidden">
                {pull.labels.map((label) => (
                  <LabelName key={label.name} {...label} />
                ))}
              </span>
            )}
            <span className="ms-auto shrink-0">
              <Counts added={pull.additions} removed={pull.deletions} />
            </span>
          </span>
        </ItemRow>
      ))}
    </ul>
  );
}
