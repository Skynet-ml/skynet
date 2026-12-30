"use client";

import { useState } from "react";

import { updateProgressLabel } from "@/shared/layout/update-button";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { screenText } from "@/shared/lib/screen-texts";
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
import type { OpenChat, UpdateActions, UpdateChannel, UpdateState } from "../types";
import { useUpdateStep } from "./use-update-step";

const CHANNELS: UpdateChannel[] = ["stable", "preview"];

/** The version of the app, its next update step and its channel, as rows of the Account settings tab. */
export function UpdateSettings({
  version,
  checkedAt,
  channel,
  onChannelChange,
  ...update
}: {
  /** The installed version, or null while it loads. */
  version: string | null;
  checkedAt: string | null;
  channel: UpdateChannel;
  onChannelChange: (channel: UpdateChannel) => void;
  state: UpdateState;
  chats: OpenChat[];
  notes: string[];
  actions: UpdateActions;
}) {
  const { state, actions } = update;
  const text = screenText("app_update");
  const { run, dialog } = useUpdateStep(update);
  const [nextChannel, setNextChannel] = useState<UpdateChannel | null>(null);
  const failed = state.kind === "failed";
  const busy = state.kind === "checking" || state.kind === "installing";
  const status =
    state.kind === "current"
      ? checkedAt
        ? text("current", { time: formatRelativeTime(checkedAt) })
        : text("never_checked")
      : state.kind === "failed"
        ? null
        : text(`${state.kind}_line`, { version: "version" in state ? state.version : "" });
  const action =
    state.kind === "available"
      ? text("download")
      : state.kind === "ready" || state.kind === "installing"
        ? text("restart_now")
        : text("check");
  return (
    <div>
      <SettingsRow
        icon={ArrowsClockwise}
        label={text("title")}
        description={
          version === null ? (
            <TextBone>{text("installed", { version: "1.00.0" })}</TextBone>
          ) : (
            <span className="flex flex-col gap-0.5">
              <span>{text("installed", { version })}</span>
              {status && <span role="status">{status}</span>}
            </span>
          )
        }
      >
        {state.kind !== "downloading" && !failed && (
          <Button
            size="sm"
            variant={state.kind === "ready" ? "default" : "outline"}
            disabled={busy || version === null}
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
            aria-label={text("downloading_line", { version: state.version })}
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
            message={text(`failed_${state.step}`)}
            action={
              <Button size="xs" variant="outline" onClick={run ?? undefined}>
                {text("retry")}
              </Button>
            }
          />
        </div>
      )}
      <SettingsRow icon={Stack} label={text("channel")} description={text(`${channel}_help`)}>
        <Select value={channel} onValueChange={(value) => setNextChannel(value as UpdateChannel)}>
          <SelectTrigger
            size="sm"
            aria-label={text("channel")}
            className={`${TOUCH_FIELD_SM} ${SETTINGS_SELECT_CLASS}`}
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {CHANNELS.map((option) => (
              <SelectItem key={option} value={option}>
                {text(option)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </SettingsRow>
      <ConfirmDialog
        open={nextChannel !== null}
        onOpenChange={(open) => !open && setNextChannel(null)}
        title={text(nextChannel === "preview" ? "to_preview" : "to_stable")}
        description={text(nextChannel === "preview" ? "to_preview_help" : "to_stable_help")}
        confirmLabel={text("switch")}
        cancelLabel={text("cancel")}
        onConfirm={() => {
          if (nextChannel) onChannelChange(nextChannel);
          setNextChannel(null);
        }}
      />
      {dialog}
    </div>
  );
}
