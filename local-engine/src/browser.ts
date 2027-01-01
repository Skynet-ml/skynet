/** What the user sets for the browser of the agents, and the servers that run on this computer. The pages of the desktop app are in `browser-host.ts`, those of T3's own browser in `browser-pages.ts`. */
import { renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { BrowserHost } from "./browser-host.ts";
import { createBrowserPages } from "./browser-pages.ts";
import type { T3Connection } from "./connection.ts";
import type { Context } from "./context.ts";
import { projectFor } from "./project.ts";
import { changeProjectSettings, projectSettings } from "./project-settings.ts";
import { WS_METHODS, id, type RpcInput, type RpcStreamValue } from "./t3.ts";
import { LocalChatError, type BrowserAccess, type BrowserApi, type BrowserReport, type LocalServer } from "./types.ts";

type Report = RpcInput<typeof WS_METHODS.previewReportProfiles>;

/** T3's reasons for a server that stays. */
const STOP_ERRORS: Readonly<Record<string, "not_found" | "unsupported" | "refused">> = {
  "not-found": "not_found",
  // Its group of processes also holds an agent or a shell.
  "shared-group": "refused",
  unsupported: "unsupported",
};

type FoundServers = RpcStreamValue<typeof WS_METHODS.subscribeDiscoveredLocalServers>["servers"];

const toServers = (servers: FoundServers): readonly LocalServer[] =>
  servers.map((server) => {
    const chatId = server.agent?.threadId ?? server.terminal?.threadId;
    return { host: server.host, port: server.port, url: server.url, name: server.processName, pid: server.pid, ...(chatId ? { chatId } : {}) };
  });

/** The servers of now. T3 looks for them before it sends the first list. */
export const readServers = (connection: T3Connection): Promise<readonly LocalServer[]> =>
  new Promise((resolve, reject) => {
    const end = connection.subscribe(
      WS_METHODS.subscribeDiscoveredLocalServers,
      () => ({}),
      ({ servers }) => {
        resolve(toServers(servers));
        end();
      },
      reject,
    );
  });

/** T3's server reads this choice from the settings file of T3's own desktop app (`apps/server/src/preview/ThreadBrowser.ts`), which Skynet does not have. */
function writeLinkTarget(baseDir: string, browserLinkTarget: BrowserReport["linkTarget"]): void {
  const file = join(baseDir, "userdata", "client-settings.json");
  const temporary = `${file}.${process.pid}`;
  writeFileSync(temporary, JSON.stringify({ settings: { browserLinkTarget } }), { mode: 0o600 });
  renameSync(temporary, file);
}

export function createBrowser(context: Context, host?: BrowserHost, baseDir?: string): BrowserApi {
  const { connection, shell } = context;
  let report: Report | undefined;
  // T3 keeps the profiles for one connection only.
  connection.onState((state) => {
    if (state === "connected" && report) connection.call(WS_METHODS.previewReportProfiles, report).catch(() => {});
  });

  async function access(project: string | undefined): Promise<BrowserAccess> {
    const { own, general } = await projectSettings(connection, project ?? "");
    return { on: general.enableAgentBrowserAccess, folder: own.enableAgentBrowserAccess ?? null };
  }

  return {
    ...createBrowserPages(context),
    watchServers: (onChange, onError) =>
      connection.subscribe(
        WS_METHODS.subscribeDiscoveredLocalServers,
        () => ({}),
        ({ servers }) => onChange(toServers(servers)),
        onError,
      ),
    async stopServer(pid, port) {
      try {
        await connection.call(WS_METHODS.previewStopLocalServer, { pid, port });
      } catch (error) {
        const code = STOP_ERRORS[((error as LocalChatError).cause as { reason?: string } | undefined)?.reason ?? ""];
        throw code ? new LocalChatError(code, "The server stays on.", { cause: error }) : error;
      }
    },
    async agentAccess(folder) {
      await shell.ready();
      return access(folder === undefined ? undefined : shell.projectIdForFolder(folder));
    },
    async setAgentAccess({ on, folder }) {
      let project: string | undefined;
      if (folder !== undefined) {
        project = await projectFor(context, folder);
        await changeProjectSettings(connection, project, { enableAgentBrowserAccess: on ?? undefined });
      } else if (on === null) {
        throw new LocalChatError("invalid", "Only a folder can follow the general choice.");
      } else {
        await connection.call(WS_METHODS.serverUpdateSettings, { patch: { enableAgentBrowserAccess: on } });
      }
      host?.accessChanged();
      return access(project);
    },
    async report({ profiles, defaultProfileId, recordingFrameRate, linkTarget }) {
      if (baseDir) writeLinkTarget(baseDir, linkTarget);
      report = { profiles: profiles.map((profile) => ({ ...profile, id: id(profile.id) })), defaultProfileId: id(defaultProfileId), recordingFrameRate } as Report;
      await connection.call(WS_METHODS.previewReportProfiles, report);
    },
    async clearProfile(profileId) {
      await connection.call(WS_METHODS.previewClearProfile, { profileId: id(profileId) });
    },
  };
}
