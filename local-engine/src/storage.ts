/** The size of T3's own database file, as T3 reports it. */
import type { Context } from "./context.ts";
import { WS_METHODS } from "./t3.ts";
import type { StorageApi } from "./types.ts";

/** T3 sends null until it reads the file for the first time, so the answer can take a moment. */
const WAIT_MS = 5_000;

export function createStorage({ connection }: Pick<Context, "connection">, waitMs = WAIT_MS): StorageApi {
  return {
    async database() {
      let stop = () => {};
      let timer: NodeJS.Timeout | undefined;
      try {
        return await new Promise((resolve, reject) => {
          timer = setTimeout(() => resolve(null), waitMs);
          stop = connection.subscribe(
            WS_METHODS.serverGetDatabaseStorage,
            () => ({}),
            (status) => {
              if (status) resolve({ bytes: status.databaseBytes, freeBytes: status.reclaimableBytes });
            },
            reject,
          );
        });
      } finally {
        clearTimeout(timer);
        stop();
      }
    },
  };
}
