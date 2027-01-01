"use client";

import {
  DEFAULT_CHAT_ROW_LAYOUT,
  moveChatRowItem,
  parseChatRowLayout,
  storeChatRowLayout,
  type ChatRowItem,
  type ChatRowLayout,
  type ChatRowPlace,
} from "@/shared/lib/chat-row-layout";
import { setDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import {
  CaretDown,
  CaretUp,
  Clock,
  Folder,
  GitBranch,
  GitPullRequest,
  HardDrives,
  PushPin,
  Robot,
  Rows,
  Target,
  Terminal,
  TreeStructure,
  type Icon,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import { PrefSelect } from "./PrefRows";

const ICONS: Record<ChatRowItem, Icon> = {
  project: Folder,
  branch: GitBranch,
  place: HardDrives,
  time: Clock,
  terminals: Terminal,
  subagents: TreeStructure,
  issues: Target,
  agent: Robot,
  pull: GitPullRequest,
  pin: PushPin,
};

const save = (layout: ChatRowLayout) => setDevicePrefs({ chatRowLayout: storeChatRowLayout(layout) });

/** Which facts a chat row of the sidebar shows, where, and in which order. */
export function ChatRowLayoutRow() {
  const { chatRowLayout } = useDevicePrefs();
  const layout = parseChatRowLayout(chatRowLayout);
  const names: Record<ChatRowItem, string> = {
    project: msg("settings.browser.project"),
    branch: msg("settings.sidebar.row.branch"),
    place: msg("settings.sidebar.row.place"),
    time: msg("settings.sidebar.row.time"),
    terminals: msg("settings.sidebar.row.terminals"),
    subagents: msg("settings.sidebar.row.subagents"),
    issues: msg("settings.sidebar.row.issues"),
    agent: msg("settings.sidebar.row.agent"),
    pull: msg("settings.sidebar.row.pull"),
    pin: msg("settings.sidebar.row.pin"),
  };
  return (
    <>
      <SettingsRow
        icon={Rows}
        label={msg("settings.sidebar.row")}
        description={msg("settings.sidebar.row.description")}
      >
        <Button
          size="sm"
          variant="outline"
          disabled={chatRowLayout === ""}
          onClick={() => save(DEFAULT_CHAT_ROW_LAYOUT)}
        >
          {msg("settings.sidebar.row.reset")}
        </Button>
      </SettingsRow>
      <ul className="pb-3 ps-7" aria-label={msg("settings.sidebar.row")}>
        {layout.map(({ id, at }, i) => (
          <li key={id} className="flex items-center gap-1">
            <div className="min-w-0 flex-1">
              <PrefSelect<ChatRowPlace>
                icon={ICONS[id]}
                label={names[id]}
                value={at}
                options={[
                  { value: "beside", label: msg("settings.sidebar.row.beside") },
                  { value: "below", label: msg("settings.sidebar.row.below") },
                  { value: "hidden", label: msg("settings.sidebar.row.hidden") },
                ]}
                onChange={(next) =>
                  save(layout.map((item) => (item.id === id ? { id, at: next } : item)))
                }
              />
            </div>
            {([-1, 1] as const).map((by) => {
              const label = msg(by < 0 ? "sidebar.chats.move_up" : "sidebar.chats.move_down");
              const Arrow = by < 0 ? CaretUp : CaretDown;
              return (
                <TooltipButton key={by} tooltip={label}>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    className="text-muted-foreground hover:text-foreground"
                    aria-label={`${label}: ${names[id]}`}
                    disabled={i + by < 0 || i + by >= layout.length}
                    onClick={() => save(moveChatRowItem(layout, id, by))}
                  >
                    <Arrow aria-hidden />
                  </Button>
                </TooltipButton>
              );
            })}
          </li>
        ))}
      </ul>
    </>
  );
}
