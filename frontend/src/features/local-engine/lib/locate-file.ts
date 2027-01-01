import { engineCall } from "./client";

/** The file that a link of a chat means when none is at its path as written, or null to open the path as written. */
export const locateEngineFile = (chatId: string, path: string) =>
  engineCall<{ folder: string; path: string } | null>("files", "locate", chatId, path).catch(
    () => null,
  );
