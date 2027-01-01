"use client";

import * as React from "react";

import { isKnownEngineChat } from "@/features/local-engine/chats";
import {
  ApiError,
  getChatPullRequests,
  setPullRequestFollowUp,
  type ChatPullRequest,
  type FollowUpOptions,
} from "@/shared/lib/api";
import { parseSourceKey } from "@/shared/lib/api-route";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { Switch } from "@/shared/ui/primitives/switch";

const STOPPED_LABELS = {
  closed: "agent.follow_up.stopped.closed",
  moved: "agent.follow_up.stopped.moved",
  budget: "agent.follow_up.stopped.budget",
  limit: "agent.follow_up.stopped.limit",
  shared: "agent.follow_up.stopped.shared",
  workspace: "agent.follow_up.stopped.workspace",
  disconnected: "agent.follow_up.stopped.disconnected",
  failed: "agent.follow_up.stopped.failed",
  ci_files: "agent.follow_up.stopped.ci_files",
  unpublished: "agent.follow_up.stopped.unpublished",
  // Follow-up stays on, and only the comments start no turn.
  comments: "agent.follow_up.stopped.comments",
} as const;

/**
 * The pull requests that a web chat opened, or that a local chat watches, each with the switch of its follow-up.
 * The switch approves later pushes, so its text says what Skynet sends and where.
 *
 * The caller keys it with the chat, so another chat starts empty. A chat of the local engine shows nothing here:
 * the engine has its own watch, with its switch in `EngineLinkedPulls`, and two watches would start each turn twice.
 *
 * Args:
 *   chatId: The chat's id on the server.
 *   busy: The agent works now. The list is read when a turn ends, never on a timer.
 *   options: The model, effort, language and local permission mode of the follow-up turns: the ones that
 *     the chat uses now.
 */
export function PullRequestFollowUps({
  chatId,
  busy,
  options,
}: {
  chatId: string;
  busy: boolean;
  options: FollowUpOptions;
}) {
  const [pulls, setPulls] = React.useState<readonly ChatPullRequest[]>([]);
  const [saving, setSaving] = React.useState<string | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const textId = React.useId();
  const inEngine = isKnownEngineChat(parseSourceKey(chatId).id);

  React.useEffect(() => {
    if (inEngine || busy || saving !== null) return;
    const read = new AbortController();
    getChatPullRequests(chatId, read.signal)
      .then(({ items }) => {
        // An answer from before a change must not put the old position back.
        if (!read.signal.aborted) setPulls(items);
      })
      // The chat works without the list; the next turn's end reads it again.
      .catch(() => undefined);
    return () => read.abort();
  }, [chatId, busy, saving, inEngine]);

  const change = async (pull: ChatPullRequest, on: boolean) => {
    setSaving(pull.id);
    setError(null);
    try {
      const next = await setPullRequestFollowUp(pull.id, on, options);
      setPulls((before) => before.map((other) => (other.id === next.id ? next : other)));
    } catch (failure) {
      setError(
        failure instanceof ApiError && failure.status === 409
          ? failure.message
          : msg("agent.follow_up.failed"),
      );
    } finally {
      setSaving(null);
    }
  };

  if (inEngine || pulls.length === 0) return null;
  const local = isLocalMode();
  return (
    <div className="px-4 py-1">
      <ul className="divide-y divide-border rounded-lg border border-border bg-card">
        {pulls.map((pull) => {
          const reason =
            local && pull.stopped === "disconnected"
              ? "agent.follow_up.stopped.disconnected.local"
              : STOPPED_LABELS[pull.stopped as keyof typeof STOPPED_LABELS];
          return (
            <li key={pull.id} className="flex items-center gap-3 px-3 py-2 text-sm">
              <div className="min-w-0 flex-1">
                <a
                  href={pull.url}
                  target="_blank"
                  rel="noreferrer"
                  className="block truncate underline-offset-2 hover:underline"
                >
                  <bdi dir="ltr">
                    {pull.repository}#{pull.number}
                  </bdi>
                </a>
                <p id={`${textId}-${pull.id}`} className="text-xs text-muted-foreground">
                  {msg(local ? "agent.follow_up.explanation.local" : "agent.follow_up.explanation")}{" "}
                  <bdi dir="ltr" className="break-all font-mono">
                    {pull.branch}
                  </bdi>
                </p>
                {reason && (
                  <p role="status" className="text-xs font-medium">
                    {msg(reason)}
                  </p>
                )}
              </div>
              <Switch
                checked={pull.follow_up}
                disabled={saving !== null}
                onCheckedChange={(on) => void change(pull, on)}
                aria-label={formatMsg("agent.follow_up.switch", { number: pull.number })}
                aria-describedby={`${textId}-${pull.id}`}
              />
            </li>
          );
        })}
      </ul>
      {error && (
        <p role="alert" className="px-1 pt-1 text-xs text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
