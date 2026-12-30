"use client";

import * as React from "react";

import { LinkBreak, Plus } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Switch } from "@/shared/ui/primitives/switch";
import { BusyLabel } from "@/shared/ui/spinner";

import { engineCall, engineWatch } from "../lib/client";
import type { LinkedPullRequest } from "../lib/files-types";
import { engineMsg } from "../lib/text";

/** The words of a failure for the user. The engine's own text says why it refused. */
export const failureText = (error: unknown) =>
  error instanceof Error && error.message ? error.message : engineMsg("local_engine.git.failed");

/**
 * The pull requests of an engine chat: link one by its address, unlink it, and let the chat follow it.
 *
 * Args:
 *   chatId: The chat.
 *   adding: The user asked for the address field.
 *   onAdded: The field closes.
 *   onOpen: Shows the pull request beside the chat; false when there is no pane.
 */
export function EngineLinkedPulls({
  chatId,
  adding,
  onAdded,
  onOpen,
}: {
  chatId: string;
  adding: boolean;
  onAdded: () => void;
  onOpen?: (url: string) => boolean;
}) {
  const [pulls, setPulls] = React.useState<readonly LinkedPullRequest[]>([]);
  const [url, setUrl] = React.useState("");
  const [saving, setSaving] = React.useState<string | null>(null);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(
    () =>
      engineWatch<readonly LinkedPullRequest[]>(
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
      onAdded();
    }
  };

  if (pulls.length === 0 && !adding) return null;
  return (
    <div className="px-4 py-1">
      <ul className="divide-y divide-border rounded-lg border border-border bg-card">
        {pulls.map((pull) => (
          <li key={pull.url} className="flex items-center gap-3 px-3 py-2 text-sm">
            <div className="min-w-0 flex-1">
              <a
                href={pull.url}
                target="_blank"
                rel="noreferrer"
                onClick={(event) => {
                  if (event.metaKey || event.ctrlKey || event.shiftKey) return;
                  if (onOpen?.(pull.url)) event.preventDefault();
                }}
                className="block truncate underline-offset-2 hover:underline"
              >
                <bdi dir="ltr">
                  {pull.repository}#{pull.number}
                </bdi>{" "}
                {pull.title && <bdi>{pull.title}</bdi>}
              </a>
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
              disabled={saving !== null}
              aria-label={engineMsg("local_engine.pulls.unlink", { number: pull.number })}
              onClick={() =>
                void change(pull.url, () => engineCall("pullRequests", "unlink", chatId, pull.url))
              }
            >
              <LinkBreak aria-hidden="true" />
            </Button>
            <Switch
              checked={pull.watching}
              disabled={saving !== null}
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
              <Button type="submit" size="xs" disabled={saving !== null || !url.trim()}>
                <BusyLabel busy={saving === "link"} name="engine-link-pull">
                  <Plus aria-hidden="true" />
                  {engineMsg("local_engine.pulls.link")}
                </BusyLabel>
              </Button>
            </form>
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
