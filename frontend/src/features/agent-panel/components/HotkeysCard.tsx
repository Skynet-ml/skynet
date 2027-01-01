"use client";

import * as React from "react";
import { motion, useReducedMotion } from "motion/react";

import { Keyboard, X } from "@/shared/ui/icons";
import { isMac } from "@/shared/hooks/use-is-mac";
import { useDevicePrefs, type DevicePrefs } from "@/shared/lib/device-prefs";
import { keyInUse, keyLabels, keyOfCommand, useKeyRules, type ActiveKeyRule, type KeyCommand } from "@/shared/lib/key-rules";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { Button } from "@/shared/ui/primitives/button";

const EASE = [0.16, 1, 0.3, 1] as const;

/** The keys of each shortcut the chat has now, with the message key of what it does. */
function shortcuts(
  mod: string,
  { sendKey, followUp }: Pick<DevicePrefs, "sendKey" | "followUp">,
): Array<[string[], MessageKey]> {
  // With Enter as the send key, Cmd/Ctrl+Enter does what Enter does not do while a reply runs.
  const steerKeys = sendKey === "enter" && followUp === "steer" ? ["Enter"] : [mod, "Enter"];
  const steers = sendKey === "enter" || followUp === "steer";
  return [
    [[mod, "K"], "agent.hotkeys.search"],
    [["/"], "agent.hotkeys.commands"],
    [sendKey === "enter" ? ["Enter"] : [mod, "Enter"], "agent.hotkeys.send"],
    [sendKey === "enter" ? ["Shift", "Enter"] : ["Enter"], "agent.hotkeys.newline"],
    ...(steers ? [[steerKeys, "agent.hotkeys.steer"] as [string[], MessageKey]] : []),
    [["Tab"], "agent.hotkeys.queue"],
    [[mod, "Shift", "Enter"], "agent.hotkeys.send_now"],
    [[mod, "Alt", "Enter"], "agent.hotkeys.send_new"],
    [[mod, "Alt", "Shift", "Enter"], "agent.hotkeys.send_next"],
    [["↑", "↓"], "agent.hotkeys.history"],
    [[mod, "S"], "agent.hotkeys.stash"],
    [[mod, "Shift", "D"], "agent.hotkeys.dictate"],
    [[mod, "Shift", "A"], "agent.hotkeys.mode"],
    [["1–9"], "agent.hotkeys.answer"],
    // A browser opens a window with Cmd+N.
    [window.skynetDesktop ? [mod, "N"] : [mod, "Shift", "O"], "agent.hotkeys.new_chat"],
    [[mod, "Shift", "["], "agent.hotkeys.previous_chat"],
    [[mod, "Shift", "]"], "agent.hotkeys.next_chat"],
    // A browser owns these keys for its tabs.
    ...(window.skynetDesktop
      ? ([
          [[mod, "1–9"], "agent.hotkeys.jump_chat"],
          [["Ctrl", "Tab"], "agent.hotkeys.recent_chats"],
          [["F6"], "agent.hotkeys.next_area"],
          [["Shift", "F6"], "agent.hotkeys.previous_area"],
          [[mod, "Shift", "T"], "agent.hotkeys.reopen_tab"],
        ] as Array<[string[], MessageKey]>)
      : []),
    [[mod, "Shift", "P"], "agent.hotkeys.pin_chat"],
    [[mod, "Shift", "U"], "agent.hotkeys.unread_chat"],
    [[mod, "B"], "agent.hotkeys.sidebar"],
    [["Esc"], "agent.hotkeys.close"],
  ];
}

/** The commands of the card whose keys the user can change. */
const COMMAND_OF: Partial<Record<MessageKey, KeyCommand>> = {
  "agent.hotkeys.search": "commandPalette.toggle",
  "agent.hotkeys.send_now": "thread.steerQueuedMessage",
  "agent.hotkeys.send_new": "composer.sendAndNewThread",
  "agent.hotkeys.send_next": "composer.sendAndNextThread",
  "agent.hotkeys.stash": "composer.stash",
  "agent.hotkeys.dictate": "composer.dictation",
  "agent.hotkeys.mode": "composer.mode",
  "agent.hotkeys.new_chat": "chat.new",
  "agent.hotkeys.previous_chat": "thread.previous",
  "agent.hotkeys.next_chat": "thread.next",
  "agent.hotkeys.recent_chats": "thread.recent.next",
  "agent.hotkeys.next_area": "workspace.focusNext",
  "agent.hotkeys.previous_area": "workspace.focusPrevious",
  "agent.hotkeys.reopen_tab": "view.reopenClosed",
  "agent.hotkeys.pin_chat": "thread.pin",
  "agent.hotkeys.unread_chat": "thread.toggleRead",
  "agent.hotkeys.sidebar": "sidebar.toggle",
};

/** Commands that have keys only when the engine gives them. */
const ENGINE_ROWS: ReadonlyArray<[KeyCommand, MessageKey]> = [
  ["composer.sendBackground", "keybindings.send_background"],
  ["thread.editQueuedMessage", "keybindings.edit_queued"],
  ["thread.popout", "keybindings.pop_out"],
  ["thread.regenerateTitle", "sidebar.chats.regenerate_title"],
  ["chat.find", "keybindings.find"],
  ["thread.stop", "keybindings.stop_reply"],
  ["modelPicker.toggle", "agent.model_menu.label"],
  ["editor.openFavorite", "keybindings.editor"],
  ["filePicker.toggle", "submit.agentic_ide.review.jump_to_file"],
  ["rightPanel.toggle", "keybindings.panel_toggle"],
  ["rightPanel.toggleMaximized", "keybindings.panel_full"],
  ["diff.toggle", "keybindings.changes_toggle"],
  ["preview.toggle", "keybindings.browser_toggle"],
  ["navigation.back", "keybindings.back"],
  ["navigation.forward", "keybindings.forward"],
  ["usage.open", "keybindings.usage"],
  ["appearance.cycle", "keybindings.appearance"],
  ["theme.select", "keybindings.theme"],
  ["themeEditor.toggle", "keybindings.theme_editor"],
  ["terminal.toggle", "keybindings.terminal_toggle"],
  ["terminal.new", "keybindings.terminal_new"],
  ["terminal.split", "keybindings.terminal_split"],
  ["terminal.splitVertical", "keybindings.terminal_split_vertical"],
  ["terminal.previous", "keybindings.terminal_previous"],
  ["terminal.next", "keybindings.terminal_next"],
  ["terminal.close", "keybindings.terminal_close"],
];

/** The nine keys that open a chat by its place as one row, or null when they are not one set. */
function jumpKeys(rules: readonly ActiveKeyRule[], mac: boolean): string[] | null {
  const keys = Array.from({ length: 9 }, (_, at) =>
    keyOfCommand(rules, `thread.jump.${at + 1}` as KeyCommand),
  );
  const start = keys[0]?.slice(0, -1);
  if (start === undefined || keys.some((key, at) => key !== `${start}${at + 1}`)) return null;
  return [...keyLabels(keys[0]!, mac).slice(0, -1), "1–9"];
}

/** The rows with the user's own keys. A command without keys has no row. */
function withRules(
  rows: Array<[string[], MessageKey]>,
  rules: readonly ActiveKeyRule[],
  mac: boolean,
  { modSends, alternateSteers }: { modSends: boolean; alternateSteers: boolean },
): Array<[string[], MessageKey]> {
  const keysOfCommand = (command: KeyCommand) => {
    const key = keyOfCommand(rules, command);
    return key && keyLabels(keyInUse({ command, key }, modSends), mac);
  };
  const shown = [
    ...rows.map(([keys, label]) => {
      if (label === "agent.hotkeys.jump_chat") return [jumpKeys(rules, mac), label] as const;
      const command =
        alternateSteers && label === "agent.hotkeys.steer" ? "composer.sendAlternate" : COMMAND_OF[label];
      return [command ? keysOfCommand(command) : keys, label] as const;
    }),
    ...ENGINE_ROWS.map(([command, label]) => [keysOfCommand(command), label] as const),
  ];
  return shown.flatMap(([keys, label]) => (keys ? [[keys, label] as [string[], MessageKey]] : []));
}

/** The `/hotkeys` card: the chat's keyboard shortcuts, in the place of the `/session` card. */
export function HotkeysCard({
  onClose,
  onChangeKeys,
}: {
  onClose: () => void;
  /** Open the place in Settings where the user changes the keys. */
  onChangeKeys?: () => void;
}) {
  const reduce = useReducedMotion();
  const prefs = useDevicePrefs();
  const ref = React.useRef<HTMLElement>(null);
  // As the /session card: focus moves to the card, and back to the opener on close.
  React.useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const card = ref.current;
    card?.focus();
    return () => {
      const active = document.activeElement;
      const lost = !active || active === document.body || Boolean(card?.contains(active));
      if (lost && opener?.isConnected && opener !== card) opener.focus();
    };
  }, []);
  const mac = isMac();
  const fixed = shortcuts(mac ? "⌘" : "Ctrl", prefs);
  const rules = useKeyRules();
  const rows = rules
    ? withRules(fixed, rules, mac, {
        modSends: prefs.sendKey === "mod-enter",
        alternateSteers: prefs.sendKey === "enter" && prefs.followUp === "queue",
      })
    : fixed;
  return (
    <motion.section
      ref={ref}
      tabIndex={-1}
      aria-label={msg("agent.hotkeys.title")}
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        e.stopPropagation();
        onClose();
      }}
      initial={{ opacity: 0, y: reduce ? 0 : 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.28, ease: EASE }}
      className="rounded-md border border-border bg-card px-4 py-3 text-sm focus:outline-none"
    >
      <div className="mb-2 flex items-center gap-2">
        <Keyboard aria-hidden className="size-4 text-muted-foreground" />
        <h3 className="flex-1 text-sm! font-medium! text-foreground">{msg("agent.hotkeys.title")}</h3>
        <Button
          variant="ghost"
          size="icon-xs"
          onClick={onClose}
          aria-label={msg("shared.dialog.close")}
        >
          <X className="size-3.5" />
        </Button>
      </div>
      <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1.5">
        {rows.map(([keys, label]) => (
          <div key={label} className="contents">
            <dt className="text-muted-foreground">{msg(label)}</dt>
            {/* Keys read left to right in RTL too. */}
            <dd dir="ltr" className="flex justify-end gap-1">
              {keys.map((k) => (
                <kbd
                  key={k}
                  className="rounded border border-border bg-muted px-1.5 font-sans text-xs text-foreground"
                >
                  {k}
                </kbd>
              ))}
            </dd>
          </div>
        ))}
      </dl>
      {rules && onChangeKeys && (
        <Button variant="outline" size="sm" className="mt-3" onClick={onChangeKeys}>
          {msg("keybindings.open_settings")}
        </Button>
      )}
    </motion.section>
  );
}
