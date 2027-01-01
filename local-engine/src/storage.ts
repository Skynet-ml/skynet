/** The size of T3's own database file, and T3's clean-up of worktrees, browser files and logs. T3 has every rule off by default. */
import type { Context } from "./context.ts";
import { WS_METHODS, resolveWorktreeCleanup, type RpcSuccess, type StreamTag, type RpcStreamValue } from "./t3.ts";
import type { CleanupReport, CleanupRules, StorageApi } from "./types.ts";
import { toWorktreeCleanup } from "./writing-rules.ts";

type Settings = RpcSuccess<typeof WS_METHODS.serverGetSettings>;

/** T3 can keep the worktree rules in a second place. Its own resolver reads the one that counts. */
const toRules = (settings: Settings): CleanupRules => {
  return {
    ...toWorktreeCleanup(resolveWorktreeCleanup(settings, null)),
    browserFilesAfterDays: settings.storageCleanup.browserArtifactsAfterDays,
    logsAfterDays: settings.storageCleanup.logsAfterDays,
    oldToolCalls: settings.deleteOldToolCalls,
  };
};

/** T3's reason is a free English text, so it stays out. */
const toReport = (report: RpcSuccess<typeof WS_METHODS.serverRunStorageCleanup>): CleanupReport => ({
  automatic: report.trigger === "automatic",
  finishedAt: report.finishedAt,
  bytesFreed: report.bytesFreed,
  removed: report.counts.removed,
  kept: report.counts.kept,
  failed: report.counts.failed,
  entries: report.entries.map(({ kind, outcome, path, threadTitle, bytes }) => ({
    kind: kind === "browser-artifacts" ? "browser_files" : kind,
    outcome,
    path,
    chatTitle: threadTitle,
    bytes,
  })),
});

/** T3 sends null until it reads the file for the first time, so the answer can take a moment. */
const WAIT_MS = 5_000;

const GIB = 1024 ** 3;

/**
 * T3 rebuilds its database file while it starts again, and only then. It offers this from 1 GiB of free space; below that the file
 * shrinks by itself. The minutes are T3's own estimate. T3's reason for a failure is English text for its own user, so it stays out.
 */
function shrinkOffer(status: NonNullable<RpcStreamValue<typeof WS_METHODS.serverGetDatabaseStorage>>) {
  const can = status.incrementalVacuumEnabled ? status.canReclaimIncremental : status.canReclaim;
  if (can !== true || status.reclaimableBytes < GIB) return null;
  const minutes = Math.max(1, Math.ceil((status.databaseBytes - status.reclaimableBytes) / GIB / 2));
  return { minutes, failed: status.reclaimFailure !== undefined };
}

export function createStorage({ connection }: Pick<Context, "connection">, waitMs = WAIT_MS): StorageApi {
  /** The first item that `wanted` takes, or null when none comes in time. */
  const read = async <T extends StreamTag, R>(tag: T, wanted: (item: RpcStreamValue<T>) => R | undefined): Promise<R | null> => {
    let stop = () => {};
    let timer: NodeJS.Timeout | undefined;
    try {
      return await new Promise<R | null>((resolve, reject) => {
        timer = setTimeout(() => resolve(null), waitMs);
        stop = connection.subscribe(
          tag,
          () => ({}) as never,
          (item) => {
            const found = wanted(item);
            if (found !== undefined) resolve(found);
          },
          reject,
        );
      });
    } finally {
      clearTimeout(timer);
      stop();
    }
  };

  return {
    database: () =>
      read(WS_METHODS.serverGetDatabaseStorage, (status) => (status ? { bytes: status.databaseBytes, freeBytes: status.reclaimableBytes, shrink: shrinkOffer(status) } : undefined)),

    async shrinkDatabase() {
      await connection.call(WS_METHODS.serverReclaimDatabaseSpace, {});
    },

    async cleanup() {
      return toRules(await connection.call(WS_METHODS.serverGetSettings, {}));
    },

    async changeCleanup({ keepWhen, browserFilesAfterDays, logsAfterDays, oldToolCalls, ...ages }) {
      const { worktreeCleanup: own, ...settings } = await connection.call(WS_METHODS.serverGetSettings, {});
      const rules = { ...ages, ...(keepWhen === undefined ? {} : { worktreeKeepWhen: keepWhen }) };
      const patch = {
        ...(oldToolCalls === undefined ? {} : { deleteOldToolCalls: oldToolCalls }),
        storageCleanup: {
          ...rules,
          ...(browserFilesAfterDays === undefined ? {} : { browserArtifactsAfterDays: browserFilesAfterDays }),
          ...(logsAfterDays === undefined ? {} : { logsAfterDays }),
        },
        // A T3 that saved its worktree rules as `worktreeCleanup` reads them only from there.
        ...(own == null || Object.keys(rules).length === 0
          ? {}
          : { worktreeCleanup: { mode: "custom" as const, rules: own.mode === "custom" ? rules : { ...resolveWorktreeCleanup({ ...settings, worktreeCleanup: own }, null), ...rules } } }),
      };
      return toRules(await connection.call(WS_METHODS.serverUpdateSettings, { patch }));
    },

    async runCleanup() {
      return toReport(await connection.call(WS_METHODS.serverRunStorageCleanup, {}));
    },

    lastCleanup: () => read(WS_METHODS.serverGetStorageCleanupReport, (report) => report && toReport(report)),
  };
}
