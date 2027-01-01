"use client";

import { ManagedSetting } from "@/features/managed-policy";
import { useAppUpdate, type AppUpdate } from "../hooks/use-app-update";
import { useReminder } from "../hooks/use-reminder";
import { UpdateControl } from "./UpdateControl";
import { UpdateSettings } from "./UpdateSettings";

type TooltipSide = "top" | "right" | "left";

/** The Mac app's update at the end of the account row. It is nothing on the web. */
export function AppUpdateControl({ tooltipSide }: { tooltipSide?: TooltipSide }) {
  const update = useAppUpdate();
  return update && !update.managedBy && <Control update={update} tooltipSide={tooltipSide} />;
}

function Control({ update, tooltipSide }: { update: AppUpdate; tooltipSide?: TooltipSide }) {
  const { waiting, remindLater } = useReminder();
  if (update.state.kind === "ready" && waiting) return null;
  return (
    <UpdateControl
      state={update.state}
      chats={update.chats}
      notes={update.notes}
      actions={update.actions}
      tooltipSide={tooltipSide}
      onRemindLater={remindLater}
    />
  );
}

/** The version and update rows of the Account tab. They are nothing on the web. */
export function AppUpdateSettings() {
  const update = useAppUpdate();
  if (!update) return null;
  return (
    <ManagedSetting policy={update.managedBy ? { organization: update.managedBy } : null}>
      <UpdateSettings
        version={update.version}
        checkedAt={update.checkedAt === null ? null : new Date(update.checkedAt).toISOString()}
        // The update server has one version line, so the app always sends null and no choice shows.
        channel={null}
        onChannelChange={() => undefined}
        state={update.state}
        chats={update.chats}
        notes={update.notes}
        actions={update.actions}
      />
    </ManagedSetting>
  );
}
