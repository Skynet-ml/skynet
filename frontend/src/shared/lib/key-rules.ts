/**
 * The keyboard shortcuts that the user can change. The Mac app's engine saves them, and
 * `features/keybindings` puts them here. Without them (the web, remote mode, the engine off) each
 * handler keeps its fixed key.
 */
import * as React from "react";

import { isMac } from "@/shared/hooks/use-is-mac";

/** The commands whose keys the app reads from the rules. The names are the engine's. */
export const KEY_COMMANDS = [
  "commandPalette.toggle",
  "navigation.back",
  "navigation.forward",
  "usage.open",
  "appearance.cycle",
  "theme.select",
  "themeEditor.toggle",
  "chat.new",
  "thread.previous",
  "thread.next",
  "thread.recent.next",
  "thread.recent.previous",
  "thread.stop",
  "thread.steerQueuedMessage",
  "thread.editQueuedMessage",
  "thread.jump.1",
  "thread.jump.2",
  "thread.jump.3",
  "thread.jump.4",
  "thread.jump.5",
  "thread.jump.6",
  "thread.jump.7",
  "thread.jump.8",
  "thread.jump.9",
  "thread.pin",
  "thread.toggleRead",
  "thread.popout",
  "thread.regenerateTitle",
  "chat.find",
  "sidebar.toggle",
  "workspace.focusNext",
  "workspace.focusPrevious",
  "view.reopenClosed",
  "filePicker.toggle",
  "rightPanel.toggle",
  "rightPanel.toggleMaximized",
  "diff.toggle",
  "preview.toggle",
  "editor.openFavorite",
  "composer.sendAlternate",
  "composer.sendBackground",
  "composer.sendAndNewThread",
  "composer.sendAndNextThread",
  "composer.stash",
  "composer.mode",
  "composer.dictation",
  "composer.effort",
  "composer.increaseEffort",
  "composer.decreaseEffort",
  "composer.branch",
  "composer.host",
  "composer.cycleHost",
  "modelPicker.toggle",
  "terminal.toggle",
  "terminal.new",
  "terminal.split",
  "terminal.splitVertical",
  "terminal.previous",
  "terminal.next",
  "terminal.close",
  "rightPanel.new",
  "rightPanel.close",
  "preview.refresh",
  "preview.focusUrl",
  "preview.find",
  "preview.zoomIn",
  "preview.zoomOut",
  "preview.resetZoom",
  "chat.newLocal",
  "chat.newWithoutProject",
  "chat.citeSelection",
  "thread.copyReference",
  "thread.settle",
  "thread.undo",
  "thread.previousTurn",
  "thread.nextTurn",
  "threadPanel.toggle",
  "projectSearch.toggle",
  "pullRequest.copyNumber",
  "composer.workspace",
  "composer.previousWorktree",
  "modelPicker.previousProvider",
  "modelPicker.nextProvider",
  "modelPicker.jump.1",
  "modelPicker.jump.2",
  "modelPicker.jump.3",
  "modelPicker.jump.4",
  "modelPicker.jump.5",
  "modelPicker.jump.6",
  "modelPicker.jump.7",
  "modelPicker.jump.8",
  "modelPicker.jump.9",
  "usage.cost",
  "usage.tokens",
  "usage.limits",
  "usage.period.day",
  "usage.period.week",
  "usage.period.month",
  "usage.period.quarter",
] as const;

/** Runs one saved project action. The user sets its keys with the action, not in Settings. */
export type ActionCommand = `script.${string}.run`;

export type KeyCommand = (typeof KEY_COMMANDS)[number] | ActionCommand;

type Condition =
  | { readonly type: "identifier"; readonly name: string }
  | { readonly type: "not"; readonly node: Condition }
  | { readonly type: "and" | "or"; readonly left: Condition; readonly right: Condition };

export interface ActiveKeyRule {
  readonly command: string;
  /** For example `mod+shift+o`; `mod` is Cmd on a Mac and Ctrl elsewhere. */
  readonly key: string;
  readonly condition?: Condition;
}

type Keys = Pick<KeyboardEvent, "key" | "code" | "shiftKey" | "altKey" | "ctrlKey" | "metaKey">;

const HANDLED: ReadonlySet<string> = new Set(KEY_COMMANDS);

export const isActionCommand = (command: string): command is ActionCommand =>
  /^script\.[a-z0-9][a-z0-9-]*\.run$/.test(command);

export const isKeyCommand = (command: string): command is KeyCommand =>
  HANDLED.has(command) || isActionCommand(command);

let rules: readonly ActiveKeyRule[] | null = null;
const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

/** Use these rules in this window; null gives each handler its fixed key back. */
export function setKeyRules(next: readonly ActiveKeyRule[] | null): void {
  rules = next && next.filter((rule) => isKeyCommand(rule.command));
  for (const listener of listeners) listener();
}

/** The rules in use, or null when the keys are fixed. */
export const useKeyRules = () =>
  React.useSyncExternalStore(
    subscribe,
    () => rules,
    () => null,
  );

export const hasKeyRules = () => rules !== null;

let paused = false;

/** While the user records new keys in Settings, no command answers a press. */
export function pauseKeys(on: boolean): void {
  paused = on;
}

// Shift and other layouts change these characters, so the place of the key counts.
const PLACES: Readonly<Record<string, string>> = {
  BracketLeft: "[",
  BracketRight: "]",
  Comma: ",",
  Period: ".",
  Slash: "/",
  Backslash: "\\",
  Semicolon: ";",
  Quote: "'",
  Backquote: "`",
  Minus: "-",
  Equal: "=",
  Space: "space",
};

/** The key itself, without the modifiers. A Hebrew layout gives its own letter, so there the place counts. */
function keyName({ key, code }: Pick<Keys, "key" | "code">): string {
  if (/^[a-z]$/i.test(key)) return key.toLowerCase();
  const place = /^(?:Key([A-Z])|Digit(\d))$/.exec(code);
  if (place) return (place[1] ?? place[2]!).toLowerCase();
  if (PLACES[code]) return PLACES[code];
  return key === "Escape" ? "esc" : key.toLowerCase();
}

/** The keys of a press as a rule writes them, or null while only modifiers are down. */
export function keysOf(event: Keys): string | null {
  if (/^(Shift|Control|Alt|AltGraph|Meta|CapsLock|Process|Unidentified)$/.test(event.key)) return null;
  const mac = isMac();
  return [
    (mac ? event.metaKey : event.ctrlKey) && "mod",
    !mac && event.metaKey && "meta",
    mac && event.ctrlKey && "ctrl",
    event.altKey && "alt",
    event.shiftKey && "shift",
    keyName(event),
  ]
    .filter(Boolean)
    .join("+");
}

/** An event keeps its fields on its prototype, so a spread loses them. */
const plain = ({ key, code, shiftKey, altKey, ctrlKey, metaKey }: Keys): Keys => ({
  key,
  code,
  shiftKey,
  altKey,
  ctrlKey,
  metaKey,
});

/** All names of a press. Many keyboards have the plus sign on Shift, so there `mod++` is `mod+shift+=`. */
const namesOf = (event: Keys): string[] => {
  const pressed = keysOf(event);
  if (!pressed) return [];
  return event.key === "+" && event.shiftKey ? [pressed, keysOf({ ...plain(event), code: "", shiftKey: false })!] : [pressed];
};

/** The same keys on this computer: a rule may say `meta` or `ctrl` where a press gives `mod`. */
const local = (key: string) => {
  const parts = key.split("+");
  const own = isMac() ? "meta" : "ctrl";
  if (!parts.includes(own)) return key;
  return ["mod", ...parts.filter((part) => part !== own && part !== "mod")].join("+");
};

function holds(node: Condition, facts: Readonly<Record<string, boolean>>): boolean {
  if (node.type === "identifier") return node.name === "true" || facts[node.name] === true;
  if (node.type === "not") return !holds(node.node, facts);
  return node.type === "and"
    ? holds(node.left, facts) && holds(node.right, facts)
    : holds(node.left, facts) || holds(node.right, facts);
}

let panelOpen = false;

/** Tell the rules whether the panel beside the chat shows. */
export function setPanelOpen(open: boolean): void {
  panelOpen = open;
}

const shows = (part: string) => typeof document !== "undefined" && document.querySelector(part) !== null;

function factsOf(target: EventTarget | null): Record<string, boolean> {
  const at = target instanceof Element ? target : null;
  const terminalFocus = Boolean(at?.closest(".xterm"));
  return {
    terminalFocus,
    editableFocus: !terminalFocus && Boolean(at?.closest('input, textarea, [contenteditable="true"]')),
    rightPanelOpen: panelOpen,
    previewFocus: Boolean(at?.closest("[data-browser-pane]")),
    modelPickerOpen: shows(".model-search-list"),
    usagePageOpen: shows("[data-usage-tokens]"),
    isMac: isMac(),
    isDesktop: typeof window !== "undefined" && Boolean(window.skynetDesktop),
  };
}

/** What only the composer knows about itself at a key press. */
export interface ComposerFacts {
  readonly composerFocus: boolean;
  readonly composerEmpty: boolean;
  readonly turnRunning: boolean;
  /** The chat has no message yet. */
  readonly draftThreadRoute: boolean;
}

/** A new chat has no running reply, so a rule for each of the two never meets the other. */
const COMPOSER_PLACES = [
  {},
  ...[false, true].flatMap((composerEmpty) =>
    [{}, { turnRunning: true }, { draftThreadRoute: true }].map((chat) => ({
      editableFocus: true,
      composerFocus: true,
      composerEmpty,
      ...chat,
    })),
  ),
];

/** The places that a rule can tell apart on this computer. */
const places = () =>
  [
    { terminalFocus: true },
    { editableFocus: true },
    { turnRunning: true },
    { previewFocus: true },
    { previewFocus: true, editableFocus: true },
    { modelPickerOpen: true },
    { modelPickerOpen: true, editableFocus: true },
    { usagePageOpen: true },
    ...COMPOSER_PLACES,
  ].flatMap((place) =>
    [false, true].map((rightPanelOpen) => ({
      ...place,
      rightPanelOpen,
      isMac: isMac(),
      isDesktop: Boolean(window.skynetDesktop),
    })),
  );

/** Whether both rules answer the same press in some place, so that only the last one works there. */
export const sameKeys = (a: Omit<ActiveKeyRule, "command">, b: Omit<ActiveKeyRule, "command">) =>
  local(a.key) === local(b.key) &&
  places().some(
    (facts) => (!a.condition || holds(a.condition, facts)) && (!b.condition || holds(b.condition, facts)),
  );

/** False for keys of another system, and for a command that the user left without keys. */
export const worksSomewhere = (rule: Omit<ActiveKeyRule, "command">) => sameKeys(rule, rule);

const BESIDE_SEND: ReadonlySet<string> = new Set([
  "composer.sendAlternate",
  "composer.sendBackground",
  "composer.sendAndNextThread",
]);

/** With Cmd/Ctrl+Enter as the send key, a rule of the same keys needs Shift too. The saved rule stays. */
export const keyInUse = ({ command, key }: Pick<ActiveKeyRule, "command" | "key">, modSends: boolean) =>
  modSends && key === "mod+enter" && BESIDE_SEND.has(command) ? "mod+shift+enter" : key;

type Press = Keys & { readonly target?: EventTarget | null };

/** The commands of a key press by the user's rules, the one that wins last. */
function commandsOf(event: Press, composer?: ComposerFacts, modSends = false): KeyCommand[] {
  if (!rules || paused) return [];
  const pressed = namesOf(event);
  if (!pressed.length) return [];
  const facts = { ...factsOf(event.target ?? null), ...composer };
  return rules
    .filter((rule) => pressed.includes(local(keyInUse(rule, modSends))) && (!rule.condition || holds(rule.condition, facts)))
    .map((rule) => rule.command as KeyCommand);
}

/** The command of a key press by the user's rules; the last rule wins. Null without rules. */
export const commandOf = (event: Press, composer?: ComposerFacts, modSends = false): KeyCommand | null =>
  commandsOf(event, composer, modSends).at(-1) ?? null;

/**
 * The keys that work while the page in the Browser tab has focus. The desktop app reads that page's
 * keys itself, so it needs them as a list.
 *
 * Args:
 *   active: The rules in use.
 *
 * Returns:
 *   Each `preview.*` command with its keys, without a key that a later rule takes.
 */
export function pageKeys(active: readonly ActiveKeyRule[]): Array<{ command: string; key: string }> {
  const facts = { previewFocus: true, rightPanelOpen: true, isMac: isMac(), isDesktop: true };
  const winners = new Map(
    active
      .filter((rule) => !rule.condition || holds(rule.condition, facts))
      .map((rule) => [local(rule.key), rule.command]),
  );
  return [...winners].flatMap(([key, command]) => (command.startsWith("preview.") && command !== "preview.toggle" ? [{ command, key }] : []));
}

/**
 * The project actions of a key press, the last rule first. Actions of different projects can have
 * the same keys. Empty when another command has the keys.
 */
export function actionsOf(event: Press): ActionCommand[] {
  const found = commandsOf(event);
  const last = found.at(-1);
  return last && isActionCommand(last) ? found.filter(isActionCommand).reverse() : [];
}

/** Whether a press is for `command`. `fixed` is the answer of the handler's own key, for no rules. */
export const pressesCommand = (
  event: Keys & { readonly target?: EventTarget | null },
  command: KeyCommand,
  fixed: boolean,
): boolean => (rules ? commandOf(event) === command : fixed);

const MAC_NAMES: Readonly<Record<string, string>> = { mod: "⌘", meta: "⌘", ctrl: "⌃", alt: "⌥", shift: "⇧" };
const NAMES: Readonly<Record<string, string>> = { mod: "Ctrl", meta: "Meta", ctrl: "Ctrl", alt: "Alt", shift: "Shift" };
const KEY_NAMES: Readonly<Record<string, string>> = {
  arrowup: "↑",
  arrowdown: "↓",
  arrowleft: "←",
  arrowright: "→",
  enter: "↵",
  backspace: "⌫",
  esc: "Esc",
  space: "Space",
};

/** The first keys of a command that work somewhere, or null when it has none. */
export const keyOfCommand = (active: readonly ActiveKeyRule[], command: KeyCommand): string | null =>
  active.find((rule) => rule.command === command && worksSomewhere(rule))?.key ?? null;

/** The keys of a rule as the app shows them, one text for each key. */
export function keyLabels(key: string, mac: boolean): string[] {
  // The key `+` itself follows a last `+`.
  const parts = key.endsWith("++") ? [...key.slice(0, -2).split("+"), "+"] : key.split("+");
  return parts.map(
    (part, at) =>
      (at < parts.length - 1 ? (mac ? MAC_NAMES : NAMES)[part] : undefined) ??
      KEY_NAMES[part] ??
      (part.length === 1 || /^f\d+$/.test(part) ? part.toUpperCase() : part[0]!.toUpperCase() + part.slice(1)),
  );
}
