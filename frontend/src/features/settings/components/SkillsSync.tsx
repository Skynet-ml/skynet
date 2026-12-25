"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  getLocalSkillsSync,
  previewLocalSkillsSync,
  restoreLocalSkillCopy,
  updateLocalSkillsSync,
  type LocalSkillsSync,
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

type Preview = Awaited<ReturnType<typeof previewLocalSkillsSync>>["send"];

/** Say why a skill did not sync, or where it is off. */
function skipText(reason: string, name: string): string {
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
      ? run(async () => setPreview((await previewLocalSkillsSync()).send))
      : change(() => updateLocalSkillsSync(false));

  return (
    <section className="flex flex-col gap-2.5">
      <SettingsRow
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
              {sync.waiting.map(({ name, digest, side }) => (
                <li key={`${side}-${name}`} className={ITEM}>
                  <span dir="auto" className="min-w-0 break-words">
                    {side === "web"
                      ? formatMsg("settings.skills.sync.incoming", { name })
                      : formatMsg("settings.skills.sync.waiting", { name })}
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="shrink-0"
                    disabled={busy}
                    onClick={() =>
                      void change(() => updateLocalSkillsSync(true, [{ name, digest, side }]))
                    }
                    aria-label={
                      side === "web"
                        ? formatMsg("settings.skills.sync.add_aria", { name })
                        : formatMsg("settings.skills.sync.send_aria", { name })
                    }
                  >
                    {side === "web"
                      ? msg("settings.skills.sync.add")
                      : msg("settings.skills.sync.send")}
                  </Button>
                </li>
              ))}
              {sync.skipped.map(({ name, reason }) => (
                <li key={`${reason}-${name}`} className={ITEM}>
                  <span dir="auto" className="min-w-0 break-words text-muted-foreground">
                    {skipText(reason, name)}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {sync.copies.length > 0 && (
            <>
              <SettingsHeading icon={ArrowCounterClockwise}>
                {msg("settings.skills.sync.copies")}
              </SettingsHeading>
              <ul className={LIST}>
                {sync.copies.map(({ id, name, side, digest, trusted, kept_at }) => (
                  <li key={id} className={ITEM}>
                    <span className="flex min-w-0 flex-col">
                      <span dir="auto" className="truncate text-sm">
                        {name}
                      </span>
                      <span className="text-muted-foreground">
                        {side === "web"
                          ? formatMsg("settings.skills.sync.copy_web", {
                              time: formatRelativeTime(kept_at),
                            })
                          : formatMsg("settings.skills.sync.copy_mac", {
                              time: formatRelativeTime(kept_at),
                            })}
                      </span>
                      {!trusted && (
                        <span dir="auto" className="break-words">
                          {formatMsg("settings.skills.sync.incoming", { name })}
                        </span>
                      )}
                    </span>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="shrink-0"
                      disabled={busy}
                      onClick={() =>
                        void change(() => restoreLocalSkillCopy(id, trusted ? undefined : digest))
                      }
                      aria-label={
                        trusted
                          ? formatMsg("submit.agentic_ide.review.restore_file", { path: name })
                          : formatMsg("settings.skills.sync.add_aria", { name })
                      }
                    >
                      {trusted
                        ? msg("submit.agentic_ide.review.restore")
                        : msg("settings.skills.sync.add")}
                    </Button>
                  </li>
                ))}
              </ul>
            </>
          )}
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
        {preview?.length === 0 ? (
          <p className="text-sm text-muted-foreground">{msg("settings.skills.sync.none")}</p>
        ) : (
          <div className="flex flex-col gap-2">
            <p className="text-sm">{msg("settings.skills.sync.list")}</p>
            <ul className={`${LIST} max-h-60 overflow-y-auto`}>
              {preview?.map(({ name, secret }) => (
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
      </ConfirmDialog>
    </section>
  );
}
