import type { KeyBindings } from "@/features/local-engine/types";
import type { ActionCommand } from "@/shared/lib/key-rules";
import { changeKeys, clearKeys, currentBindings } from "./bindings";

/** The engine takes 24 characters at most in the name of an action's command. */
const ID_LENGTH = 24;

/** The engine's command for the project action with this id. */
export const actionCommand = (id: string): ActionCommand => `script.${id.slice(0, ID_LENGTH)}.run`;

const rowOf = (bindings: KeyBindings | null, id: string) =>
  bindings?.bindings.findLast(({ command }) => command === actionCommand(id)) ?? null;

/** The keys of the action, or null. */
export const keysOfAction = (bindings: KeyBindings | null, id: string): string | null =>
  rowOf(bindings, id)?.key ?? null;

/** Give the action these keys. Null takes them away. */
export async function saveActionKeys(id: string, keys: string | null): Promise<void> {
  const row = rowOf(currentBindings(), id);
  if ((row?.key ?? null) === keys) return;
  if (keys) await changeKeys(actionCommand(id), row, keys);
  else if (row) await clearKeys(row);
}
