"use client";

import * as React from "react";
import Link from "next/link";

import { Counts } from "@/features/submit/diff";
import { msg } from "@/shared/lib/messages";
import { EmptyState } from "@/shared/ui/empty-state";
import { Check, Plus, WarningCircle } from "@/shared/ui/icons";
import { ItemGroup, LabelName } from "@/shared/ui/item-details";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { SearchField } from "@/shared/ui/search-field";
import { Bone } from "@/shared/ui/skeleton";
import { cn } from "@/shared/lib/utils";
import { text } from "../text";
import type { PickItem, PullActions, PullDetail, PullSummary } from "../types";
import { StateIcon } from "./parts";

const TYPING_MS = 250;

/** Adds and removes labels or reviewers. It asks the host for the choices when it opens. */
function Picker({
  name,
  search,
  none,
  read,
  onPick,
}: {
  name: string;
  /** Missing when the host cannot search. */
  search?: string;
  none: string;
  read: (query: string) => Promise<{ items: PickItem[]; more: boolean }>;
  onPick: (item: PickItem, on: boolean) => void;
}) {
  const [open, setOpen] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const [attempt, setAttempt] = React.useState(0);
  const [found, setFound] = React.useState<{ items: PickItem[]; more: boolean } | "failed" | null>(
    null,
  );
  const latest = React.useRef(read);
  React.useEffect(() => {
    latest.current = read;
  });
  React.useEffect(() => {
    if (!open) return;
    let current = true;
    const timer = window.setTimeout(
      () => {
        latest.current(query.trim()).then(
          (answer) => current && setFound(answer),
          () => current && setFound("failed"),
        );
      },
      query ? TYPING_MS : 0,
    );
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [open, query, attempt]);

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        setFound(null);
        setQuery("");
      }}
    >
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          aria-label={name}
          title={name}
          className="text-muted-foreground max-lg:size-11"
        >
          <Plus />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="flex max-h-80 w-72 flex-col gap-1 p-1">
        {search && <SearchField value={query} onValueChange={setQuery} placeholder={search} />}
        {found === null ? (
          <LoadingState
            name="pull-request-choices"
            skeleton={
              <div className="flex flex-col gap-2 p-2">
                <Bone className="h-4 w-32" />
                <Bone className="h-4 w-24" />
              </div>
            }
          />
        ) : found === "failed" ? (
          <EmptyState
            variant="compact"
            icon={WarningCircle}
            title={text("pick_failed")}
            action={{
              label: text("retry"),
              onClick: () => {
                setFound(null);
                setAttempt(attempt + 1);
              },
            }}
          />
        ) : !found.items.length ? (
          <p className="px-2 py-1.5 text-sm text-muted-foreground">{none}</p>
        ) : (
          <div role="group" aria-label={name} className="min-h-0 overflow-y-auto">
            {found.items.map((item) => (
              <button
                key={`${item.kind ?? ""}${item.id}`}
                type="button"
                role="checkbox"
                aria-checked={item.on}
                className="flex min-h-8 w-full cursor-pointer items-center gap-2 px-2 py-1.5 text-start text-sm hover:bg-accent max-lg:min-h-11"
                onClick={() => {
                  onPick(item, !item.on);
                  setFound({
                    ...found,
                    items: found.items.map((one) => (one === item ? { ...one, on: !one.on } : one)),
                  });
                }}
              >
                <span className="flex min-w-0 flex-1">
                  <LabelName name={item.name} color={item.color ?? null} />
                </span>
                <Check aria-hidden className={cn("size-3.5", !item.on && "invisible")} />
              </button>
            ))}
            {found.more && (
              <p className="px-2 py-1.5 text-xs text-muted-foreground">{text("pick_more")}</p>
            )}
          </div>
        )}
      </PopoverContent>
    </Popover>
  );
}

const LINE_TYPES = ["code", "tests", "mocks", "generated", "docs"] as const;

/** Asks the host again when the pull request on screen gets a new head. */
function useAnswer<Of>(ask: () => Promise<Of>, head: string | null) {
  const [answer, setAnswer] = React.useState<{ of: Of } | "loading" | "failed">("loading");
  const [attempt, setAttempt] = React.useState(0);
  const latest = React.useRef(ask);
  React.useEffect(() => {
    latest.current = ask;
  });
  React.useEffect(() => {
    let current = true;
    latest.current().then(
      (of) => current && setAnswer({ of }),
      () => current && setAnswer("failed"),
    );
    return () => {
      current = false;
    };
  }, [head, attempt]);
  const again = () => {
    setAnswer("loading");
    setAttempt((last) => last + 1);
  };
  return { answer, again };
}

const Waiting = ({ name }: { name: string }) => (
  <LoadingState name={name} skeleton={<Bone className="h-4 w-32" />} />
);

function Failed({ onRetry }: { onRetry: () => void }) {
  return (
    <p className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
      {text("part_failed")}
      <Button type="button" variant="ghost" size="sm" className="max-lg:min-h-11" onClick={onRetry}>
        {text("retry")}
      </Button>
    </p>
  );
}

/** The changed lines of each type of file. */
function LineTypes({ actions, head }: { actions: PullActions; head: string | null }) {
  const { answer, again } = useAnswer(actions.breakdown, head);
  const lines = typeof answer === "object" ? answer.of : null;
  const parts = LINE_TYPES.filter((type) => lines && lines[type].additions + lines[type].deletions);
  // The host cannot tell, or no line changed.
  if (typeof answer === "object" && !parts.length) return null;
  return (
    <ItemGroup title={text("line_types")} empty={false}>
      {answer === "loading" ? (
        <Waiting name="pull-request-line-types" />
      ) : answer === "failed" ? (
        <Failed onRetry={again} />
      ) : (
        <dl className="flex flex-col gap-1 text-sm">
          {parts.map((type) => (
            <div key={type} className="flex items-center justify-between gap-2">
              <dt>{text(`lines_${type}`)}</dt>
              <dd>
                <Counts added={lines![type].additions} removed={lines![type].deletions} />
              </dd>
            </div>
          ))}
        </dl>
      )}
    </ItemGroup>
  );
}

/** The chats of this computer that work on the pull request. */
function LinkedChats({ actions, head }: { actions: PullActions; head: string | null }) {
  const { answer, again } = useAnswer(actions.chats, head);
  if (typeof answer === "object" && !answer.of.length) return null;
  return (
    <ItemGroup title={text("chats")} empty={false}>
      {answer === "loading" ? (
        <Waiting name="pull-request-chats" />
      ) : answer === "failed" ? (
        <Failed onRetry={again} />
      ) : (
        <ul className="flex flex-col text-sm">
          {answer.of.map((chat) => (
            <li key={chat.id}>
              <Link
                href={`/chat?chat=${encodeURIComponent(chat.id)}`}
                className="flex min-h-8 min-w-0 items-center gap-2 hover:underline max-lg:min-h-11"
              >
                <bdi className="min-w-0 flex-1 truncate">{chat.title}</bdi>
                {chat.archived && (
                  <span className="shrink-0 text-xs text-muted-foreground">
                    {text("chat_archived")}
                  </span>
                )}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </ItemGroup>
  );
}

/** The reviewers, the labels and the stack of a pull request. */
export function PullDetails({
  pull,
  detail,
  actions,
}: {
  pull: PullSummary;
  detail: PullDetail;
  actions: PullActions;
}) {
  const { can, reviewers, stack } = detail;
  return (
    <div className="flex flex-col gap-5">
      {(can.reviewers || reviewers.length > 0) && (
        <ItemGroup
          title={text("reviewers")}
          empty={!reviewers.length && text("no_reviewers")}
          action={
            can.reviewers && (
              <Picker
                name={text("change_reviewers")}
                search={can.searchReviewers ? text("search_people") : undefined}
                none={text("no_people")}
                read={actions.reviewers}
                onPick={actions.requestReviewer}
              />
            )
          }
        >
          <ul className="flex flex-col gap-1 text-sm">
            {reviewers.map((name) => (
              <li key={name} className="truncate">
                <bdi>{name}</bdi>
              </li>
            ))}
          </ul>
        </ItemGroup>
      )}
      {(can.labels || pull.labels.length > 0) && (
        <ItemGroup
          title={msg("issues.labels")}
          empty={!pull.labels.length && msg("issues.no_labels")}
          action={
            can.labels && (
              <Picker
                name={msg("issues.change_labels")}
                none={msg("issues.no_labels")}
                read={actions.labels}
                onPick={actions.setLabel}
              />
            )
          }
        >
          <div className="flex flex-wrap gap-x-3 gap-y-1 text-sm">
            {pull.labels.map((label) => (
              <LabelName key={label.name} {...label} />
            ))}
          </div>
        </ItemGroup>
      )}
      {stack && (
        <ItemGroup title={text("stack")} empty={false}>
          <ol className="flex flex-col text-sm">
            {stack.layers.map((layer) => {
              const current = layer.number === pull.number;
              const url = pull.url.replace(/\d+$/, String(layer.number));
              return (
                <li key={layer.number}>
                  <Link
                    href={`/pull-requests?pull=${encodeURIComponent(url)}`}
                    aria-current={current || undefined}
                    className={cn(
                      "flex min-h-8 min-w-0 items-center gap-2 hover:underline max-lg:min-h-11",
                      current && "font-medium",
                    )}
                  >
                    <StateIcon pull={layer} />
                    <bdi className="min-w-0 flex-1 truncate">{layer.title}</bdi>
                    <bdi className="shrink-0 text-xs text-muted-foreground tabular-nums">
                      #{layer.number}
                    </bdi>
                  </Link>
                </li>
              );
            })}
          </ol>
        </ItemGroup>
      )}
      <LineTypes actions={actions} head={detail.head} />
      <LinkedChats actions={actions} head={detail.head} />
    </div>
  );
}
