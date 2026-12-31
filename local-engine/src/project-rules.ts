/** The rules of one project. T3 stores only what the project replaces; every other rule follows the general one. */
import type { Context } from "./context.ts";
import { projectFor } from "./project.ts";
import { changeProjectSettings, overrideOf } from "./project-settings.ts";
import { id, resolveProjectProviderInstanceEnabled, resolveProjectSettings, WS_METHODS, type RpcSuccess } from "./t3.ts";
import { LocalChatError, type ProjectRules, type ProjectRulesApi, type ProjectRulesState } from "./types.ts";
import { RULE_NAMES, rulesToT3, t3KeyOf, toRules } from "./writing-rules.ts";

type Settings = RpcSuccess<typeof WS_METHODS.serverGetSettings>;

/** Whether each known account can work in the project; without a project, in general. */
function accountsOf(settings: Settings, projectId?: string): Record<string, boolean> {
  const own = projectId === undefined ? {} : overrideOf(settings, projectId).providerInstances;
  const accounts = Object.keys({ ...settings.providerInstances, ...own });
  return Object.fromEntries(accounts.map((account) => [account, resolveProjectProviderInstanceEnabled(settings, projectId === undefined ? null : id<never>(projectId), id<never>(account))]));
}

export function createProjectRules(context: Context): ProjectRulesApi {
  const { connection, shell } = context;

  function toState(settings: Settings, projectId: string | undefined): ProjectRulesState {
    if (projectId === undefined) return { rules: { ...toRules(settings), accounts: accountsOf(settings) }, own: [] };
    const resolved = resolveProjectSettings(settings, id<never>(projectId));
    const isOwn = (name: keyof ProjectRules) => {
      const key = t3KeyOf(name);
      // T3 gives no source for the accounts.
      return key === "providerInstances" ? Object.keys(overrideOf(settings, projectId).providerInstances ?? {}).length > 0 : resolved.sources[key] === "project";
    };
    return { rules: { ...toRules(resolved.settings), accounts: accountsOf(settings, projectId) }, own: RULE_NAMES.filter(isOwn) };
  }

  return {
    async get(folder) {
      await shell.ready();
      const projectId = shell.projectIdForFolder(folder.replace(/(?<=.)\/+$/, ""));
      return toState(await connection.call(WS_METHODS.serverGetSettings, {}), projectId);
    },

    async change(folder, { set = {}, reset = [] }) {
      const unknown = reset.find((name) => !RULE_NAMES.includes(name));
      if (unknown !== undefined) throw new LocalChatError("invalid", `${JSON.stringify(unknown)} is not one of these rules.`);
      const change = { ...Object.fromEntries(reset.map((name) => [t3KeyOf(name), undefined])), ...rulesToT3(set) };
      const projectId = await projectFor(context, folder);
      const saved = await changeProjectSettings(connection, projectId, (own) => {
        if (!("providerInstances" in change)) return change;
        // T3 keeps the stored accounts when a change leaves them out, so a reset sends an empty set.
        const accounts = reset.includes("accounts") ? {} : own.providerInstances;
        return { ...change, providerInstances: { ...accounts, ...(change.providerInstances as object | undefined) } };
      });
      return toState(saved, projectId);
    },
  };
}
