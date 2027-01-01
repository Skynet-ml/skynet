"use client";

import { useState } from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ArrowsClockwise, Stack } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { SETTINGS_SELECT_CLASS, SettingsRow } from "@/shared/ui/settings-row";
import { TextBone } from "@/shared/ui/skeleton";
import { BusyLabel } from "@/shared/ui/spinner";
import { TaskProgress } from "@/shared/ui/task-progress";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { updateProgressLabel } from "../lib/progress";
import type { OpenChat, UpdateActions, UpdateChannel, UpdateSnapshot, UpdateState } from "../types";
import { useUpdateStep } from "./use-update-step";

const CHANNELS: UpdateChannel[] = ["stable", "preview"];

/** The version of the app, its next update step and its channel, as rows of the Account settings tab. */
export function UpdateSettings({
  version,
  checkedAt,
  channel,
  previewOffBy,
  switchBlock,
  onChannelChange,
  ...update
}: {
  /** The installed version, or null while it loads. */
  version: string | null;
  checkedAt: string | null;
  /** Null hides the choice. */
  channel: UpdateChannel | null;
  /** The organization that turned the preview versions off. */
  previewOffBy?: string;
  /** The version of the channel that cannot read the database of this one. */
  switchBlock?: UpdateSnapshot["switchBlock"];
  onChannelChange: (channel: UpdateChannel) => void;
  state: UpdateState;
  chats: OpenChat[] | null;
  notes: string[];
  actions: UpdateActions;
}) {
  const { state, actions } = update;
  const { run, dialog } = useUpdateStep(update);
  const [nextChannel, setNextChannel] = useState<UpdateChannel | null>(null);
  const failed = state.kind === "failed";
  const previewBlocked = channel === "preview" && previewOffBy !== undefined;
  const busy = state.kind === "checking" || state.kind === "installing";
  const status =
    state.kind === "current"
      ? checkedAt
        ? msg("app_update.current", { time: formatRelativeTime(checkedAt) })
        : msg("app_update.never_checked")
      : state.kind === "failed"
        ? null
        : msg(`app_update.${state.kind}_line`, { version: "version" in state ? state.version : "" });
  const action =
    state.kind === "available"
      ? msg("app_update.download")
      : state.kind === "ready" || state.kind === "installing"
        ? msg("app_update.restart_now")
        : msg("app_update.check");
  return (
    <div>
      <SettingsRow
        icon={ArrowsClockwise}
        label={msg("app_update.title")}
        description={
          version === null ? (
            <TextBone>{msg("app_update.installed", { version: "1.00.0" })}</TextBone>
          ) : (
            <span className="flex flex-col gap-0.5">
              <span>{msg("app_update.installed", { version })}</span>
              {status && <span role="status">{status}</span>}
            </span>
          )
        }
      >
        {state.kind !== "downloading" && !failed && (
          <Button
            size="sm"
            variant={state.kind === "ready" ? "default" : "outline"}
            disabled={busy || version === null || (previewBlocked && state.kind === "current")}
            onClick={run ?? actions.check}
          >
            <BusyLabel busy={busy} name={`app-update-${state.kind}`}>
              {action}
            </BusyLabel>
          </Button>
        )}
      </SettingsRow>
      {state.kind === "downloading" && (
        <div className="space-y-1 py-3 sm:ps-7">
          <TaskProgress
            aria-label={msg("app_update.downloading_line", { version: state.version })}
            value={state.progress?.received}
            max={state.progress?.total}
          />
          <p className="text-xs text-muted-foreground tabular-nums">
            {updateProgressLabel(state.progress, getActiveIntlLocale())}
          </p>
        </div>
      )}
      {failed && (
        <div className="py-3">
          <InlineErrorRow
            message={msg(`app_update.failed_${state.step}`)}
            action={
              <Button size="xs" variant="outline" onClick={run ?? undefined}>
                {msg("app_update.retry")}
              </Button>
            }
          />
        </div>
      )}
      {channel && (
        <>
          <SettingsRow icon={Stack} label={msg("app_update.channel")} description={
              previewBlocked
                ? msg("app_update.preview_off", { organization: previewOffBy })
                : switchBlock
                  ? msg(`app_update.switch_blocked_${switchBlock.reason}`, { version: switchBlock.version })
                  : msg(`app_update.${channel}_help`)
            }
          >
            <Select
              value={channel}
              disabled={state.kind === "downloading" || state.kind === "installing"}
              onValueChange={(value) => setNextChannel(value as UpdateChannel)}
            >
              <SelectTrigger
                size="sm"
                aria-label={msg("app_update.channel")}
                className={`${TOUCH_FIELD_SM} ${SETTINGS_SELECT_CLASS}`}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {CHANNELS.map((option) => (
                  <SelectItem
                    key={option}
                    value={option}
                    disabled={option === "preview" && previewOffBy !== undefined}
                  >
                    {msg(`app_update.${option}`)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </SettingsRow>
          <ConfirmDialog
            open={nextChannel !== null}
            onOpenChange={(open) => !open && setNextChannel(null)}
            title={msg(nextChannel === "preview" ? "app_update.to_preview" : "app_update.to_stable")}
            description={msg(nextChannel === "preview" ? "app_update.to_preview_help" : "app_update.to_stable_help")}
            confirmLabel={msg("app_update.switch")}
            cancelLabel={msg("app_update.cancel")}
            onConfirm={() => {
              if (nextChannel) onChannelChange(nextChannel);
              setNextChannel(null);
            }}
          />
        </>
      )}
      {dialog}
    </div>
  );
}
