"use client";

import { screenText } from "@/shared/lib/screen-texts";
import { CheckCircle, GitMerge } from "@/shared/ui/icons";
import { NumberInput } from "@/shared/ui/number-input";
import { PrefSwitch } from "@/shared/ui/pref-rows";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { DEFAULT_CHAT_LIST_SETTINGS, type ChatListSettingsRowsProps } from "../settings";
import { SnoozeChoicesRow } from "./SnoozeChoicesRow";

const text = screenText("organise_chats_settings");

/** The Chat list part of the Chat tab: when a chat is done by itself, and the Snooze menu. */
export function ChatListSettingsRows({ settings, onChange }: ChatListSettingsRowsProps) {
  const days = settings?.doneAfterDays ?? null;
  return (
    <>
      <SettingsRow
        inline={days === null}
        icon={CheckCircle}
        label={text("auto_done")}
        description={text("auto_done_description")}
      >
        {settings ? (
          <>
            {days !== null && (
              <span className="flex items-center gap-2 pe-1">
                <NumberInput
                  size="sm"
                  className="w-28"
                  min={1}
                  max={90}
                  value={days}
                  aria-label={text("days_label")}
                  onChange={(doneAfterDays) => onChange({ doneAfterDays })}
                />
                <span className="text-xs text-muted-foreground">{text("days")}</span>
              </span>
            )}
            <Switch
              checked={days !== null}
              aria-label={text("auto_done")}
              onCheckedChange={(on) =>
                onChange({ doneAfterDays: on ? DEFAULT_CHAT_LIST_SETTINGS.doneAfterDays : null })
              }
            />
          </>
        ) : (
          <Bone className="h-5 w-9 rounded-full" />
        )}
      </SettingsRow>
      <PrefSwitch
        icon={GitMerge}
        label={text("on_merge")}
        description={text("on_merge_description")}
        checked={settings?.doneOnMerge ?? null}
        onChange={(doneOnMerge) => onChange({ doneOnMerge })}
      />
      <SnoozeChoicesRow
        choices={settings?.snoozeChoices ?? null}
        onChange={(snoozeChoices) => onChange({ snoozeChoices })}
      />
    </>
  );
}
