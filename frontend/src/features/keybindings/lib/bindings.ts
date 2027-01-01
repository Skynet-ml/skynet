import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { KeyBinding, KeyBindings, KeyRule } from "@/features/local-engine/types";
import { isKeyCommand, setKeyRules } from "@/shared/lib/key-rules";

const outsideTerminal: Pick<KeyBinding, "when" | "condition"> = {
  when: "!terminalFocus",
  condition: { type: "not", node: { type: "identifier", name: "terminalFocus" } },
};
const inDesktopApp: Pick<KeyBinding, "when" | "condition"> = {
  when: "isDesktop",
  condition: { type: "identifier", name: "isDesktop" },
};
const inComposer: Pick<KeyBinding, "when" | "condition"> = {
  when: "composerFocus",
  condition: { type: "identifier", name: "composerFocus" },
};

/** Skynet's own defaults. The engine has these commands without keys, with keys that Skynet uses for something else, or with a condition that Skynet cannot check. */
const OWN: readonly KeyBinding[] = [
  { command: "thread.toggleRead", key: "mod+shift+u", ...outsideTerminal, custom: false },
  { command: "thread.stop", key: "esc", ...outsideTerminal, custom: false },
  // The engine's Cmd+Enter only sends in Skynet.
  { command: "composer.sendAndNextThread", key: "mod+alt+shift+enter", ...inComposer, custom: false }, // gitleaks:allow
  { command: "thread.recent.next", key: "ctrl+tab", ...inDesktopApp, custom: false },
  { command: "thread.recent.previous", key: "ctrl+shift+tab", ...inDesktopApp, custom: false },
];

export const hasOwnDefault = (command: string) => OWN.some((own) => own.command === command);

/** The engine gives these keys to the next chat. In Skynet they switch between the recent chats. */
const SWITCHER = /^ctrl\+(shift\+)?tab$/;

/** The bindings that Skynet uses, with its own defaults first: the last match wins. */
export function appBindings({ bindings }: KeyBindings): KeyBinding[] {
  const used = bindings.filter(
    ({ command, key, custom }) =>
      isKeyCommand(command) && (custom || !(hasOwnDefault(command) || SWITCHER.test(key))),
  );
  const own = OWN.filter(
    ({ command }) => isKeyCommand(command) && !used.some((rule) => rule.command === command),
  );
  return [...own, ...used];
}

let current: KeyBindings | null = null;
export const currentBindings = () => current;
let version = 0;
const listeners = new Set<() => void>();

/** Use these keys in this window. Null: the engine has none to give, so the keys are the fixed ones. */
export function publishBindings(next: KeyBindings | null): void {
  version++;
  current = next;
  setKeyRules(next && appBindings(next));
  for (const listener of listeners) listener();
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};
export const useBindings = () =>
  React.useSyncExternalStore(
    subscribe,
    () => current,
    () => null,
  );

/** Read the saved keys and use them. */
export async function readBindings(): Promise<KeyBindings> {
  const at = version;
  const answer = await engineCall<KeyBindings>("keybindings", "list");
  // A change that the user made during the read is newer.
  if (at === version) publishBindings(answer);
  return answer;
}

const ruleOf = ({ command, key, when }: KeyRule): KeyRule => ({ command, key, when });

async function save(rule: KeyRule, replace?: KeyRule): Promise<void> {
  const args = replace ? [ruleOf(rule), ruleOf(replace)] : [ruleOf(rule)];
  publishBindings(await engineCall<KeyBindings>("keybindings", "set", ...args));
}

/** The engine knows nothing of Skynet's own defaults, so there is nothing to put a rule in the place of. */
const place = (row: KeyBinding | null) => (row === null || OWN.includes(row) ? undefined : row);

/** A command without keys has the condition `false`; with new keys it works in its default places again. */
function whenOf(row: KeyBinding | null): string {
  if (row === null) return "";
  if (row.when !== "false") return row.when;
  const own = OWN.find(({ command }) => command === row.command);
  return own?.when ?? row.original?.when ?? "";
}

export const changeKeys = (command: string, row: KeyBinding | null, key: string) =>
  save({ command, key, when: whenOf(row) }, place(row));

export async function addKeys(command: string, row: KeyBinding, key: string): Promise<void> {
  // A saved rule takes the place of Skynet's own default, so that default must be a saved rule too.
  if (OWN.includes(row)) await save(row);
  await save({ command, key, when: whenOf(row) });
}

/** Keep the keys, and let them work in other places. */
export const changeWhen = (row: KeyBinding, when: string) =>
  save({ command: row.command, key: row.key, when }, place(row));

/** Take the keys from a command. A rule that the user added goes; a default stays, without a place where it works. */
export const clearKeys = (row: KeyBinding) =>
  row.custom && !row.original ? removeKeys(row) : save({ ...row, when: "false" }, place(row));

async function removeKeys(row: KeyBinding): Promise<void> {
  publishBindings(await engineCall<KeyBindings>("keybindings", "remove", ruleOf(row)));
}

/** Give a changed command its default keys back. */
export const resetKeys = (row: KeyBinding) =>
  row.original ? save(row.original, row) : removeKeys(row);
