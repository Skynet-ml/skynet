"use client";

import * as React from "react";

import { Counts } from "@/features/submit";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { cn } from "@/shared/lib/utils";
import { CountPill } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { Check, FunnelSimple, GitPullRequest, WarningCircle } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { SearchField } from "@/shared/ui/search-field";
import { Segmented } from "@/shared/ui/segmented";
import { Bone } from "@/shared/ui/skeleton";
import { text } from "../text";
import type { DraftComment, Load, PullActions, PullDetail, PullState, PullSummary } from "../types";
import { CHECKS_TONE, Mark, REVIEW_TONE, StateIcon, stateName } from "./parts";
import { PullView } from "./PullView";

type Scope = "reviewing" | "mine" | "all";
type Sort = "updated" | "ready" | "small";
const SCOPES: Scope[] = ["reviewing", "mine", "all"];
const STATES: PullState[] = ["open", "merged", "closed"];
const SORTS: Sort[] = ["updated", "ready", "small"];

const inScope = (pull: PullSummary, scope: Scope) =>
  scope === "all" || (scope === "mine" ? pull.mine : pull.reviewRequested);

const ready = (pull: PullSummary) =>
  Number(pull.checks === "passing" || pull.checks === "none") +
  Number(pull.review === "approved") +
  Number(pull.mergeability === "mergeable") -
  Number(pull.isDraft);
const ORDER: Record<Sort, (a: PullSummary, b: PullSummary) => number> = {
  updated: (a, b) => b.updatedAt.localeCompare(a.updatedAt),
  ready: (a, b) => ready(b) - ready(a),
  small: (a, b) => a.additions + a.deletions - (b.additions + b.deletions),
};

export interface PullRequestsProps {
  pulls: PullSummary[];
  load: Load;
  openId: string | null;
  onOpen: (id: string | null) => void;
  /** The open pull request; null while it loads. */
  detail: PullDetail | null;
  detailLoad: Load;
  actions: PullActions;
}

/** Line comments wait here, so they stay when the user reads another pull request. */
function useDrafts() {
  const [drafts, setDrafts] = React.useState<Record<string, DraftComment[]>>({});
  return (id: string) => ({
    drafts: drafts[id] ?? [],
    setDrafts: (next: DraftComment[]) => setDrafts((all) => ({ ...all, [id]: next })),
  });
}

export function PullRequests({
  pulls,
  load,
  openId,
  onOpen,
  detail,
  detailLoad,
  actions,
}: PullRequestsProps) {
  const [scope, setScope] = React.useState<Scope>("reviewing");
  const [state, setState] = React.useState<PullState>("open");
  const [sort, setSort] = React.useState<Sort>("updated");
  const [query, setQuery] = React.useState("");
  const draftsOf = useDrafts();

  const current = pulls.find((pull) => pull.id === openId);
  const needle = query.trim().toLowerCase();
  const inState = pulls.filter((pull) => pull.state === state);
  const shown = inState
    .filter(
      (pull) =>
        inScope(pull, scope) &&
        `${pull.title} ${pull.repository} #${pull.number} ${pull.author} ${pull.headBranch}`
          .toLowerCase()
          .includes(needle),
    )
    .sort(ORDER[sort]);

  const view = current && (
    <PullView
      key={current.id}
      pull={current}
      detail={detail}
      load={detailLoad}
      actions={actions}
      {...draftsOf(current.id)}
      onBack={() => onOpen(null)}
    />
  );

  const choice = (selected: boolean, label: string, onSelect: () => void) => (
    <DropdownMenuItem key={label} role="menuitemradio" aria-checked={selected} onSelect={onSelect}>
      <span className="flex-1">{label}</span>
      <Check aria-hidden className={cn("size-3.5", !selected && "invisible")} />
    </DropdownMenuItem>
  );
  const toolbar = (
    <div className="flex flex-wrap items-center gap-2 px-4 pb-3">
      <Segmented
        size="sm"
        fitLabels
        label={text("title")}
        value={scope}
        onChange={setScope}
        className={cn("w-full", !current && "md:w-96")}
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
        onValueChange={setQuery}
        placeholder={text("search")}
        className="min-w-40 flex-1"
      />
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label={text("filter")}
            className={cn("max-lg:size-11", state === "open" && "text-muted-foreground")}
          >
            <FunnelSimple />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-44">
          <DropdownMenuLabel>{text("state")}</DropdownMenuLabel>
          {STATES.map((value) =>
            choice(state === value, text(`state_${value}`), () => setState(value)),
          )}
          <DropdownMenuSeparator />
          <DropdownMenuLabel>{text("sort")}</DropdownMenuLabel>
          {SORTS.map((value) =>
            choice(sort === value, text(`sort_${value}`), () => setSort(value)),
          )}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );

  let body: React.ReactNode;
  if (load === "loading") {
    body = <LoadingState name="pull-requests" skeleton={<ListBones />} />;
  } else if (load === "failed") {
    body = (
      <EmptyState
        variant="compact"
        icon={WarningCircle}
        title={text("failed")}
        action={{ label: text("retry"), onClick: actions.reload }}
      />
    );
  } else if (!shown.length) {
    const filtered = Boolean(needle) || state !== "open";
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
                onClick: () => {
                  setQuery("");
                  setState("open");
                },
              }
            : undefined
        }
      />
    );
  } else {
    body = <PullRows pulls={shown} openId={openId} onOpen={onOpen} />;
  }

  return (
    <div className="flex h-full min-h-0 w-full flex-1">
      <section
        aria-label={text("title")}
        className={cn(
          "min-w-0 flex-col",
          current
            ? "hidden w-[22rem] shrink-0 border-e border-border/60 lg:flex"
            : "mx-auto flex w-full max-w-4xl",
        )}
      >
        <h1 className="px-4 pt-4 pb-3 text-lg! font-semibold">{text("title")}</h1>
        {toolbar}
        <div className="min-h-0 flex-1 overflow-y-auto border-t border-border/60">{body}</div>
      </section>
      {view && <div className="flex min-w-0 flex-1 flex-col">{view}</div>}
    </div>
  );
}

function ListBones() {
  return (
    <div className="flex flex-col">
      {["w-3/4", "w-1/2", "w-2/3", "w-3/5", "w-1/2"].map((width, n) => (
        <div key={n} className="flex flex-col gap-2 border-b border-border/40 px-4 py-3.5">
          <Bone className={cn("h-3.5", width)} />
          <Bone className="h-2.5 w-2/5" />
        </div>
      ))}
    </div>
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
        <li key={pull.id} className="border-b border-border/40">
          <button
            type="button"
            aria-current={pull.id === openId || undefined}
            onClick={() => onOpen(pull.id)}
            className="flex w-full cursor-pointer gap-2.5 px-4 py-3 text-start transition-colors hover:bg-accent/55 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring aria-[current]:bg-accent"
          >
            <StateIcon pull={pull} className="mt-0.5" />
            <span className="flex min-w-0 flex-1 flex-col gap-1">
              <bdi className="line-clamp-2 text-sm font-medium break-words">{pull.title}</bdi>
              <span className="flex min-w-0 gap-2 text-xs text-muted-foreground">
                <bdi className="truncate">
                  {pull.repository} #{pull.number}
                </bdi>
                <bdi className="truncate">{pull.author}</bdi>
                <span className="ms-auto shrink-0">{formatRelativeTime(pull.updatedAt)}</span>
              </span>
              <span className="flex min-w-0 items-center gap-3 text-xs text-muted-foreground">
                <WaitsOn pull={pull} />
                <span className="ms-auto shrink-0">
                  <Counts added={pull.additions} removed={pull.deletions} />
                </span>
              </span>
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

/** The pull request of a chat, in the pane beside it. */
export function ChatPullRequest({
  pull,
  detail,
  load,
  actions,
}: {
  pull: PullSummary;
  detail: PullDetail | null;
  load: Load;
  actions: PullActions;
}) {
  const draftsOf = useDrafts();
  return (
    <PullView pull={pull} detail={detail} load={load} actions={actions} {...draftsOf(pull.id)} />
  );
}
