import type { SnoozeChoice } from "./snooze-choices";

export interface ChatListSettings {
  /** Days with nothing new before a chat is done by itself, 1 to 90. Null: never. */
  doneAfterDays: number | null;
  /** A merged or closed pull request marks its chat as done. */
  doneOnMerge: boolean;
  /** A chat with an open pull request is not done by itself. */
  keepWithPullRequest: boolean;
  /** A chat that stops at a usage limit is snoozed until the limit resets. */
  snoozeAtLimit: boolean;
  snoozeChoices: readonly SnoozeChoice[];
  /** While `hideTagged` is on, the lists leave out each chat with one of `hiddenTags`. */
  hideTagged: boolean;
  hiddenTags: readonly string[];
}

export const DEFAULT_CHAT_LIST_SETTINGS: ChatListSettings = {
  doneAfterDays: 7,
  doneOnMerge: true,
  keepWithPullRequest: false,
  snoozeAtLimit: false,
  hideTagged: false,
  hiddenTags: [],
  snoozeChoices: [
    { kind: "after", minutes: 60 },
    { kind: "after", minutes: 180 },
    { kind: "at", day: "today", time: "18:00" },
    { kind: "at", day: "tomorrow", time: "09:00" },
    { kind: "at", day: "sunday", time: "09:00" },
  ],
};

export interface ChatListSettingsRowsProps {
  /** Null while the saved choices load. */
  settings: ChatListSettings | null;
  onChange: (patch: Partial<ChatListSettings>) => void;
}
