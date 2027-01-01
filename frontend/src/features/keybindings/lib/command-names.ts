import { isActionCommand, type KeyCommand } from "@/shared/lib/key-rules";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";

const NAMES: Partial<Record<KeyCommand, MessageKey>> = {
  "commandPalette.toggle": "agent.hotkeys.search",
  "navigation.back": "keybindings.back",
  "navigation.forward": "keybindings.forward",
  "usage.open": "keybindings.usage",
  "appearance.cycle": "keybindings.appearance",
  "chat.new": "agent.hotkeys.new_chat",
  "thread.previous": "agent.hotkeys.previous_chat",
  "thread.next": "agent.hotkeys.next_chat",
  "thread.recent.next": "keybindings.recent_next",
  "thread.recent.previous": "keybindings.recent_previous",
  "thread.stop": "keybindings.stop_reply",
  "thread.steerQueuedMessage": "agent.hotkeys.send_now",
  "thread.editQueuedMessage": "keybindings.edit_queued",
  "thread.pin": "agent.hotkeys.pin_chat",
  "thread.toggleRead": "agent.hotkeys.unread_chat",
  "thread.popout": "keybindings.pop_out",
  "thread.regenerateTitle": "sidebar.chats.regenerate_title",
  "chat.find": "keybindings.find",
  "sidebar.toggle": "agent.hotkeys.sidebar",
  "workspace.focusNext": "agent.hotkeys.next_area",
  "workspace.focusPrevious": "agent.hotkeys.previous_area",
  "view.reopenClosed": "agent.hotkeys.reopen_tab",
  "filePicker.toggle": "submit.agentic_ide.review.jump_to_file",
  "diff.toggle": "keybindings.changes_toggle",
  "preview.toggle": "keybindings.browser_toggle",
  "editor.openFavorite": "keybindings.editor",
  "composer.sendAlternate": "keybindings.send_alternate",
  "composer.sendBackground": "keybindings.send_background",
  "composer.sendAndNewThread": "agent.hotkeys.send_new",
  "composer.sendAndNextThread": "agent.hotkeys.send_next",
  "composer.stash": "agent.hotkeys.stash",
  "composer.mode": "agent.hotkeys.mode",
  "composer.dictation": "agent.hotkeys.dictate",
  "composer.effort": "agent.hotkeys.effort",
  "composer.increaseEffort": "agent.hotkeys.effort_up",
  "composer.decreaseEffort": "agent.hotkeys.effort_down",
  "composer.branch": "agent.hotkeys.branch",
  "composer.host": "agent.hotkeys.computer",
  "composer.cycleHost": "agent.hotkeys.next_computer",
  "modelPicker.toggle": "agent.model_menu.label",
  "terminal.toggle": "keybindings.terminal_toggle",
  "terminal.new": "keybindings.terminal_new",
  "terminal.split": "keybindings.terminal_split",
  "terminal.splitVertical": "keybindings.terminal_split_vertical",
  "terminal.previous": "keybindings.terminal_previous",
  "terminal.next": "keybindings.terminal_next",
  "terminal.close": "keybindings.terminal_close",
  "rightPanel.toggle": "keybindings.panel_toggle",
  "rightPanel.toggleMaximized": "keybindings.panel_full",
  "rightPanel.new": "keybindings.panel_new",
  "rightPanel.close": "keybindings.panel_close",
};

/** What a command does, as Settings and the shortcuts card say it. */
export function commandName(command: KeyCommand): string {
  if (isActionCommand(command)) return msg("keybindings.project_action");
  const name = NAMES[command];
  return name ? msg(name) : formatMsg("keybindings.jump", { n: command.slice("thread.jump.".length) });
}
