"use client";

import { ManagedRow } from "@/features/managed-policy";
import { msg } from "@/shared/lib/messages";
import { CheckCircle, GitMerge } from "@/shared/ui/icons";
import { NumberInput } from "@/shared/ui/number-input";
import { PrefSwitch } from "@/shared/ui/pref-rows";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { DEFAULT_CHAT_LIST_SETTINGS, type ChatListSettingsRowsProps } from "../settings";
import { SnoozeChoicesRow } from "./SnoozeChoicesRow";


/** The Chat list part of the Chat tab: when a chat is done by itself, and the Snooze menu. */
export function ChatListSettingsRows({ settings, onChange }: ChatListSettingsRowsProps) {
  const days = settings?.doneAfterDays ?? null;
  return (
    <>
      <ManagedRow paths={["sidebarAutoSettleAfterDays"]}>
        <SettingsRow
          inline={days === null}
          icon={CheckCircle}
          label={msg("organise_chats_settings.auto_done")}
          description={msg("organise_chats_settings.auto_done_description")}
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
                    aria-label={msg("organise_chats_settings.days_label")}
                    onChange={(doneAfterDays) => onChange({ doneAfterDays })}
                  />
                  <span className="text-xs text-muted-foreground">{msg("organise_chats_settings.days")}</span>
                </span>
              )}
              <Switch
                checked={days !== null}
                aria-label={msg("organise_chats_settings.auto_done")}
                onCheckedChange={(on) =>
                  onChange({ doneAfterDays: on ? DEFAULT_CHAT_LIST_SETTINGS.doneAfterDays : null })
                }
              />
            </>
          ) : (
            <Bone className="h-5 w-9 rounded-full" />
          )}
        </SettingsRow>
      </ManagedRow>
      <ManagedRow paths={["sidebarAutoSettleOnMerge"]}>
        <PrefSwitch
          icon={GitMerge}
          label={msg("organise_chats_settings.on_merge")}
          description={msg("organise_chats_settings.on_merge_description")}
          checked={settings?.doneOnMerge ?? null}
          onChange={(doneOnMerge) => onChange({ doneOnMerge })}
        />
      </ManagedRow>
      <ManagedRow paths={["snoozePresets"]}>
        <SnoozeChoicesRow
          choices={settings?.snoozeChoices ?? null}
          onChange={(snoozeChoices) => onChange({ snoozeChoices })}
        />
      </ManagedRow>
    </>
  );
}
