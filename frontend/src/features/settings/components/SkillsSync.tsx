"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  getLocalSkillsSync,
  getLocalSkillVersionFiles,
  previewLocalSkillsSync,
  restoreLocalSkillCopy,
  updateLocalSkillsSync,
  type LocalSkillsSync,
  type LocalSkillVersion,
} from "@/shared/lib/api";
import { useCachedResource } from "@/shared/hooks/use-cached-resource";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ArrowCounterClockwise, BookOpenText } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";

const POLL_MS = 3000;
const LIST = "flex flex-col divide-y divide-border/50 rounded-lg border border-border/50";
const ITEM = "flex items-center justify-between gap-3 px-3 py-2 text-xs";

type Preview = Awaited<ReturnType<typeof previewLocalSkillsSync>>;

/** Keep the direction of a name apart from the sentence around it. */
const isolated = (name: string) => `\u2068${name}\u2069`;

/** Say why a skill did not sync, or where it is off. */
function skipText(reason: string, skill: string): string {
  const name = isolated(skill);
  switch (reason) {
    case "link":
      return formatMsg("settings.skills.sync.skip_link", { name });
    case "too_large":
      return formatMsg("settings.skills.sync.skip_too_large", { name });
    case "full":
      return formatMsg("settings.skills.sync.skip_full", { name });
    case "unreadable":
      return formatMsg("settings.skills.sync.skip_unreadable", { name });
    case "off":
      return formatMsg("settings.skills.sync.skip_off", { name });
    case "web_off":
      return formatMsg("settings.skills.sync.web_off", { name });
    default:
      return formatMsg("settings.skills.sync.skip_refused", { name });
  }
}

/** Say when the last sync ended, or that one runs now. */
function stateText(sync: Extract<LocalSkillsSync, { on: true }>): string {
  if (sync.syncing) return msg("settings.skills.sync.running");
  if (!sync.synced_at) return msg("settings.skills.sync.never");
  return formatMsg("settings.skills.sync.last", { time: formatRelativeTime(sync.synced_at) });
}

/** Say why the last sync stopped. */
function errorText(error: "offline" | "failed" | "folder"): string {
  if (error === "offline") return msg("settings.skills.sync.offline");
  if (error === "folder") return msg("settings.skills.sync.folder");
  return msg("settings.skills.sync.failed");
}

/** Say who wrote a version. */
function sourceText(source: string): string {
  if (source === "mac") return msg("settings.skills.sync.source_mac");
  if (source === "this_mac") return msg("settings.skills.sync.source_this_mac");
  if (source === "api_token") return msg("settings.skills.sync.source_api_token");
  return msg("settings.skills.sync.source_unknown");
}

/** Say what a version is for this Mac. */
function versionText({ name: skill, digest, replaces }: LocalSkillVersion): string {
  const name = isolated(skill);
  if (replaces === null) return formatMsg("settings.skills.sync.review_blocked", { name });
  if (replaces === "") return formatMsg("settings.skills.sync.review_new", { name });
  if (replaces === digest) return formatMsg("settings.skills.sync.review_same", { name });
  return formatMsg("settings.skills.sync.review_changed", { name });
}

const CHANGES = {
  added: "replay.files.added",
  changed: "replay.files.modified",
  removed: "replay.files.removed",
} as const;

/**
 * A version that needs an approval: what it is, who wrote it, and its files against this Mac.
 * Another device wrote the names and the texts, so they show only as plain text.
 * The parent gives it a new `key` for another version or another state of this Mac.
 */
function VersionReview({
  version,
  busy,
  onAdd,
}: {
  version: LocalSkillVersion;
  busy: boolean;
  onAdd: () => void;
}) {
  const { id, name, digest, source, replaces } = version;
  const { data, failed, loading, reload } = useCachedResource(
    `local:skills-sync:${versionKey(version)}`,
    () => getLocalSkillVersionFiles(id, digest),
  );
  // The folder changed between the two reads, so these files are not the difference that the row names.
  const moved = data !== undefined && data.replaces !== replaces;
  const files = moved ? undefined : data?.files;
  return (
    <div className="flex min-w-0 flex-1 flex-col gap-1.5">
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-0.5 break-words">
          <span dir="auto">{versionText(version)}</span>
          <span className="text-muted-foreground">{sourceText(source)}</span>
          {replaces !== digest && <span>{msg("settings.skills.sync.review_risk")}</span>}
        </div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="shrink-0"
          // No approval of files that the user cannot see.
          disabled={busy || !files || replaces === null}
          onClick={onAdd}
          aria-label={formatMsg("settings.skills.sync.add_aria", { name })}
        >
          {msg("settings.skills.sync.add")}
        </Button>
      </div>
      {(failed || (moved && !loading)) && (
        <InlineErrorRow
          message={msg("settings.skills.sync.review_failed")}
          className="items-center py-2"
          action={
            <RetryIconButton label={msg("settings.retry")} onClick={reload} loading={loading} />
          }
        />
      )}
      {files && files.length > 0 && (
        <ul className="flex flex-col gap-1">
          {files.map(({ path, change, text, cut, runs }) => {
            const line = (
              <>
                {msg(CHANGES[change])}{" "}
                <bdi dir="ltr" className="break-all font-mono">
                  {path}
                </bdi>
              </>
            );
            // The user agrees to a program that nobody can read here, so this shows without a click.
            const hidden = text === null && (runs || cut);
            return (
              <li key={path}>
                {change === "removed" || hidden ? (
                  line
                ) : (
                  <details>
                    <summary className="cursor-pointer">{line}</summary>
                    {text === null ? (
                      <p className="text-muted-foreground">{msg("agent.tool.file.binary")}</p>
                    ) : (
                      <pre
                        dir="auto"
                        className="max-h-60 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/40 p-2 font-mono [unicode-bidi:plaintext]"
                      >
                        {text}
                      </pre>
                    )}
                  </details>
                )}
                {hidden && (
                  <p>
                    {runs
                      ? msg("settings.skills.sync.file_runs")
                      : msg("settings.skills.sync.file_hidden")}
                  </p>
                )}
                {cut && !hidden && <p>{msg("settings.skills.sync.file_cut")}</p>}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** Name one version against one state of this Mac. */
const versionKey = ({ id, digest, replaces }: LocalSkillVersion) => `${id}:${digest}:${replaces}`;

/**
 * Settings → Skills in the Mac app: the switch that keeps the user's own skills
 * the same on this Mac and in the web chat (SKY-1407).
 */
export function SkillsSync() {
  const { data, failed, loading, reload, set, stale } = useCachedResource(
    "local:skills-sync",
    getLocalSkillsSync,
  );
  const sync = data?.on ? data : null;
  const on = sync !== null;
  // One action at a time, so an older answer cannot replace a newer one.
  const [busy, setBusy] = React.useState(false);
  // The list the user agrees to before the first skill leaves this Mac.
  const [preview, setPreview] = React.useState<Preview | null>(null);

  React.useEffect(() => {
    if (!on || busy) return;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [on, busy, reload]);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    try {
      await action();
    } catch (err) {
      if (!stale()) toast.error(userErrorMessage(err));
      // Another window can be the cause, for example when it turned the sync off.
      reload();
    } finally {
      setBusy(false);
    }
  };
  const change = (action: () => Promise<LocalSkillsSync>) =>
    run(async () => {
      set(await action());
      setPreview(null);
    });
  const toggle = (next: boolean) =>
    next
      ? run(async () => setPreview(await previewLocalSkillsSync()))
      : change(() => updateLocalSkillsSync(false));

  return (
    <section className="flex flex-col gap-2.5">
      <SettingsRow
        inline
        icon={BookOpenText}
        label={msg("settings.skills.sync.label")}
        description={msg("settings.skills.sync.description")}
      >
        <Switch
          checked={on}
          disabled={busy || !data}
          onCheckedChange={(next) => void toggle(next)}
          aria-label={msg("settings.skills.sync.label")}
        />
      </SettingsRow>
      {failed && (
        <InlineErrorRow
          message={msg("settings.skills.sync.load_failed")}
          className="items-center py-2"
          action={
            <RetryIconButton label={msg("settings.retry")} onClick={reload} loading={loading} />
          }
        />
      )}
      {sync && (
        <>
          <p role="status" className="text-xs text-muted-foreground">
            {stateText(sync)}
          </p>
          {sync.error && <InlineErrorRow message={errorText(sync.error)} />}
          {sync.waiting.length + sync.skipped.length > 0 && (
            <ul className={LIST}>
              {sync.waiting.map((row) => {
                const { name, digest, side } = row;
                const approve = () =>
                  void change(() => updateLocalSkillsSync(true, [{ name, digest, side }]));
                return row.side === "web" ? (
                  <li key={versionKey(row)} className={ITEM}>
                    <VersionReview version={row} busy={busy} onAdd={approve} />
                  </li>
                ) : (
                  <li key={`mac-${name}`} className={ITEM}>
                    <span dir="auto" className="min-w-0 break-words">
                      {formatMsg("settings.skills.sync.waiting", { name: isolated(name) })}
                    </span>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="shrink-0"
                      disabled={busy}
                      onClick={approve}
                      aria-label={formatMsg("settings.skills.sync.send_aria", { name })}
                    >
                      {msg("settings.skills.sync.send")}
                    </Button>
                  </li>
                );
              })}
              {sync.skipped.map(({ name, reason }) => (
                <li key={`${reason}-${name}`} className={ITEM}>
                  <span dir="auto" className="min-w-0 break-words text-muted-foreground">
                    {skipText(reason, name)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {data && !data.on && data.copies_hidden && (
        <>
          <SettingsHeading icon={ArrowCounterClockwise}>
            {msg("settings.skills.sync.copies")}
          </SettingsHeading>
          <p className="text-muted-foreground">{msg("settings.skills.sync.copies_hidden")}</p>
        </>
      )}
      {data && data.copies.length > 0 && (
        <>
          <SettingsHeading icon={ArrowCounterClockwise}>
            {msg("settings.skills.sync.copies")}
          </SettingsHeading>
          <ul className={LIST}>
            {data.copies.map((copy) => {
              const { id, name, side } = copy;
              const time = formatRelativeTime(copy.kept_at);
              const kept =
                side === "web"
                  ? formatMsg("settings.skills.sync.copy_web", { time })
                  : formatMsg("settings.skills.sync.copy_mac", { time });
              return copy.trusted ? (
                <li key={id} className={ITEM}>
                  <span className="flex min-w-0 flex-col">
                    <span dir="auto" className="truncate text-sm">
                      {name}
                    </span>
                    <span className="text-muted-foreground">{kept}</span>
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="shrink-0"
                    disabled={busy}
                    onClick={() => void change(() => restoreLocalSkillCopy(id))}
                    aria-label={formatMsg("submit.agentic_ide.review.restore_file", {
                      path: name,
                    })}
                  >
                    {msg("submit.agentic_ide.review.restore")}
                  </Button>
                </li>
              ) : (
                <li key={versionKey(copy)} className={`${ITEM} flex-wrap`}>
                  <span className="w-full text-muted-foreground">{kept}</span>
                  <VersionReview
                    version={copy}
                    busy={busy}
                    onAdd={() => void change(() => restoreLocalSkillCopy(id, copy.digest))}
                  />
                </li>
              );
            })}
          </ul>
        </>
      )}
      <ConfirmDialog
        open={preview !== null}
        onOpenChange={(open) => !open && setPreview(null)}
        title={msg("settings.skills.sync.confirm_title")}
        description={msg("settings.skills.sync.confirm_body")}
        confirmLabel={msg("settings.skills.sync.turn_on")}
        cancelLabel={msg("settings.security.macs.cancel")}
        onConfirm={() => void change(() => updateLocalSkillsSync(true))}
        pending={busy}
      >
        {preview?.send.length === 0 ? (
          <p className="text-sm text-muted-foreground">{msg("settings.skills.sync.none")}</p>
        ) : (
          <div className="flex flex-col gap-2">
            <p className="text-sm">{msg("settings.skills.sync.list")}</p>
            <ul className={`${LIST} max-h-60 overflow-y-auto`}>
              {preview?.send.map(({ name, secret }) => (
                <li key={name} className="flex flex-col px-3 py-2">
                  <span dir="auto" className="break-words text-sm">
                    {name}
                  </span>
                  {secret && (
                    <span className="text-xs text-muted-foreground">
                      {msg("settings.skills.sync.secret")}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
        <ul className="flex max-h-40 flex-col gap-1 overflow-y-auto text-xs text-muted-foreground">
          {preview?.skipped.map(({ name, reason }) => (
            <li key={name} dir="auto" className="break-words">
              {skipText(reason, name)}
            </li>
          ))}
        </ul>
      </ConfirmDialog>
    </section>
  );
}
