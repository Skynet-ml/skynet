"use client";

import * as React from "react";

import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { readDevicePrefs } from "@/shared/lib/device-prefs";
import { formatMsg, msg } from "@/shared/lib/messages";
import { pullBase } from "@/shared/lib/pull-links";
import { PullCard } from "@/shared/ui/agent/pull-card";
import { LinkBreak, Plus } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Switch } from "@/shared/ui/primitives/switch";
import { pullMark, StateIcon } from "@/shared/ui/pull-state";
import { BusyLabel } from "@/shared/ui/spinner";

import { engineCall, keepEngineWatch } from "../lib/client";
import type { LinkedPullRequest } from "../lib/files-types";
import { PULL_SORTS, sortedPulls, type PullSort } from "../lib/pull-order";
import { engineMsg } from "../lib/text";
import type { PullSummary } from "../types";

/** The words of a failure for the user. The engine's own text says why it refused. */
export const failureText = (error: unknown) =>
  error instanceof Error && error.message ? error.message : engineMsg("local_engine.git.failed");

const SORT = "chatPullsSort";
/** The user is still typing before this. */
const PREVIEW_WAIT_MS = 300;

function savedSort(): PullSort {
  try {
    const saved = localStorage.getItem(SORT);
    return PULL_SORTS.find((sort) => sort === saved) ?? "updated";
  } catch {
    return "updated";
  }
}

/** The checks of an open pull request, and in the full list its review, author and lines too. */
function Facts({ pull, full }: { pull: LinkedPullRequest; full: boolean }) {
  const facts = [
    full && pull.stackSize !== null && formatMsg("pull_requests.stack_size", { count: pull.stackSize }),
    pull.state === "open" && pull.checks && msg(`pull_requests.checks_${pull.checks}`),
    full && pull.state === "open" && pull.review && msg(`pull_requests.review_${pull.review}`),
    full && pull.author && <bdi>{pull.author}</bdi>,
    full && pull.additions !== null && pull.deletions !== null && (
      <bdi dir="ltr" className="tabular-nums">
        +{pull.additions} −{pull.deletions}
      </bdi>
    ),
  ].filter(Boolean);
  if (!facts.length) return null;
  return (
    <p className="text-xs text-muted-foreground">
      {facts.map((fact, i) => (
        <React.Fragment key={i}>
          {i > 0 && " · "}
          {fact}
        </React.Fragment>
      ))}
    </p>
  );
}

/** What the typed address names, so the user sees it before the link. An address that cannot be read shows nothing. */
function Preview({ chatId, url }: { chatId: string; url: string }) {
  const [pull, setPull] = React.useState<PullSummary | null>(null);
  React.useEffect(() => {
    let ended = false;
    const timer = setTimeout(
      () =>
        void engineCall<PullSummary>("pullReviews", "summary", url, chatId).then(
          (answer) => !ended && setPull(answer),
          // The link itself says why an address does not work.
          () => undefined,
        ),
      PREVIEW_WAIT_MS,
    );
    return () => {
      ended = true;
      clearTimeout(timer);
    };
  }, [chatId, url]);
  return (
    <div role="status" className="text-sm">
      {pull && (
        <div className="flex items-center gap-2 pt-2">
          <span aria-hidden className="contents">
            <StateIcon pull={pullMark(pull.state)} />
          </span>
          <span className="min-w-0 flex-1 truncate">
            <bdi dir="ltr">
              {pull.repository}#{pull.number}
            </bdi>{" "}
            <bdi>{pull.title}</bdi>
          </span>
          <span className="shrink-0 text-xs text-muted-foreground">
            {engineMsg(`local_engine.pulls.${pull.state}`)}
          </span>
        </div>
      )}
    </div>
  );
}

/**
 * The pull requests of an engine chat: link one by its address, unlink it, and let the chat follow it.
 *
 * Args:
 *   chatId: The chat.
 *   adding: The user asked for the address field.
 *   onAdded: The field closes.
 *   full: The list has a tab of its own: it can be sorted, and each row says more.
 *   onOpen: Shows the pull request beside the chat; false when there is no pane.
 */
export function EngineLinkedPulls({
  chatId,
  adding = false,
  onAdded,
  full = false,
  onOpen,
}: {
  chatId: string;
  adding?: boolean;
  onAdded?: () => void;
  full?: boolean;
  onOpen?: (url: string) => boolean;
}) {
  const [read, setPulls] = React.useState<readonly LinkedPullRequest[] | null>(null);
  const mayLink = usePairedMay("POST /local/engine/v1/pullRequests/link");
  const pulls = read ?? [];
  const [sort, setSort] = React.useState<PullSort>(savedSort);
  const [url, setUrl] = React.useState("");
  const [saving, setSaving] = React.useState<string | null>(null);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(
    () =>
      keepEngineWatch<readonly LinkedPullRequest[]>(
        "pullRequests",
        "watchLinks",
        [chatId],
        setPulls,
        // The chat works without the list, and a lost connection opens again by itself.
        () => undefined,
      ),
    [chatId],
  );

  const change = async (key: string, work: () => Promise<unknown>) => {
    setSaving(key);
    setError(null);
    try {
      await work();
      return true;
    } catch (failure) {
      setError(failureText(failure));
      return false;
    } finally {
      setSaving(null);
    }
  };
  const add = async (event: React.FormEvent) => {
    event.preventDefault();
    if (await change("link", () => engineCall("pullRequests", "link", chatId, url.trim()))) {
      setUrl("");
      onAdded?.();
    }
  };

  const typed = pullBase(url.trim());

  if (full && read?.length === 0)
    return <p className="px-4 py-1 text-sm text-muted-foreground">{msg("pull_requests.none_linked")}</p>;
  if (pulls.length === 0 && !adding) return null;
  return (
    <div className="px-4 py-1">
      {full && pulls.length > 1 && (
        <Select
          value={sort}
          onValueChange={(value) => {
            setSort(value as PullSort);
            try {
              localStorage.setItem(SORT, value);
            } catch {
              // Without storage the choice lasts until the tab closes.
            }
          }}
        >
          <SelectTrigger size="sm" aria-label={msg("pull_requests.sort")} className="mb-2">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {PULL_SORTS.map((value) => (
              <SelectItem key={value} value={value}>
                {msg(`pull_requests.sort_${value}`)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
      <ul className="divide-y divide-border rounded-lg border border-border bg-card">
        {(full ? sortedPulls(pulls, sort) : pulls).map((pull) => (
          <li
            key={pull.url}
            className="flex items-center gap-3 px-3 py-2 text-sm"
            style={
              full && pull.depth > 0
                ? { paddingInlineStart: `${0.75 + Math.min(pull.depth, 3) * 1.25}rem` }
                : undefined
            }
          >
            {pull.state && (
              <span aria-hidden className="contents">
                <StateIcon pull={{ state: pull.state, isDraft: pull.isDraft }} />
              </span>
            )}
            <div className="min-w-0 flex-1">
              <PullCard url={pull.url}>
                <a
                  href={pull.url}
                  target="_blank"
                  rel="noreferrer"
                  onClick={(event) => {
                    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                    if (readDevicePrefs().pullLinksInApp && onOpen?.(pull.url))
                      event.preventDefault();
                  }}
                  className="block truncate underline-offset-2 hover:underline"
                >
                  <bdi dir="ltr">
                    {pull.repository}#{pull.number}
                  </bdi>{" "}
                  {pull.title && <bdi>{pull.title}</bdi>}
                </a>
              </PullCard>
              <Facts pull={pull} full={full} />
              <p className="text-xs text-muted-foreground">
                {pull.state &&
                  engineMsg(
                    `local_engine.pulls.${pull.isDraft && pull.state === "open" ? "draft" : pull.state}`,
                  )}{" "}
                {engineMsg(
                  pull.watching ? "local_engine.pulls.watching" : "local_engine.pulls.not_watching",
                )}
              </p>
            </div>
            <Button
              variant="plain"
              size="icon-xs"
              disabled={saving !== null || !mayLink}
              aria-label={engineMsg("local_engine.pulls.unlink", { number: pull.number })}
              onClick={() =>
                void change(pull.url, () => engineCall("pullRequests", "unlink", chatId, pull.url))
              }
            >
              <LinkBreak aria-hidden="true" />
            </Button>
            <Switch
              checked={pull.watching}
              disabled={saving !== null || !mayLink}
              onCheckedChange={(on) =>
                void change(pull.url, () =>
                  engineCall("pullRequests", "setWatching", chatId, pull.url, on),
                )
              }
              aria-label={engineMsg("local_engine.pulls.watch", { number: pull.number })}
            />
          </li>
        ))}
        {adding && (
          <li className="px-3 py-2">
            <form className="flex items-center gap-2" onSubmit={(event) => void add(event)}>
              <Input
                autoFocus
                dir="ltr"
                type="url"
                required
                value={url}
                onChange={(event) => setUrl(event.target.value)}
                placeholder="https://github.com/owner/repo/pull/1"
                aria-label={engineMsg("local_engine.pulls.address")}
                className="h-8 min-w-0 flex-1 text-sm"
              />
              <Button type="submit" size="xs" disabled={saving !== null || !mayLink || !url.trim()}>
                <BusyLabel busy={saving === "link"} name="engine-link-pull">
                  <Plus aria-hidden="true" />
                  {engineMsg("local_engine.pulls.link")}
                </BusyLabel>
              </Button>
            </form>
            {typed && <Preview key={typed} chatId={chatId} url={typed} />}
          </li>
        )}
      </ul>
      {error && (
        <p role="alert" className="px-1 pt-1 text-xs text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
