import type { T3Connection } from "./connection.ts";
import type { Shell } from "./shell.ts";
import type { inOrder } from "./in-order.ts";
import { LocalChatError } from "./types.ts";

/** What each feature file gets. Do not import one feature file from another; add shared state here. */
export interface Context {
  readonly connection: T3Connection;
  readonly shell: Shell;
  /** The app has no `@cursor/sdk`, which T3 needs for Cursor's chats and its browser sign-in. */
  readonly cursorSdkMissing?: boolean;
  /** The user's order of the accounts, first choice first. T3 has no such setting. */
  accountOrder?: ReadonlyArray<string>;
  /** The folders whose Git status a page shows now, and how many pages. T3 fetches only for these. */
  watchedFolders?: Map<string, number>;
  /** The changes of the MCP switches of chats, one after the other (`tool-overrides.ts`). */
  switchOrder?: ReturnType<typeof inOrder>;
}

/** A method that its owner did not write yet. `rpc` names the T3 calls behind it. */
export function todo(method: string, rpc: string): (...args: never[]) => never {
  return () => {
    throw new LocalChatError("not_implemented", `${method} is not written yet. It uses ${rpc}.`);
  };
}
