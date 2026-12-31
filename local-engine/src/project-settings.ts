/** The settings of T3 that a project can replace: the merge method and the review guide. A project without its own value uses the general one. */
import type { T3Connection } from "./connection.ts";
import { id, WS_METHODS, type RpcInput, type RpcSuccess } from "./t3.ts";
import type { PullMergeMethod } from "./types.ts";

type Settings = RpcSuccess<typeof WS_METHODS.serverGetSettings>;
type Overrides = NonNullable<RpcInput<typeof WS_METHODS.serverUpdateSettings>["patch"]["projectSettingsOverrides"]>;
export type ProjectOverride = Settings["projectSettingsOverrides"][keyof Settings["projectSettingsOverrides"]];

export const overrideOf = (settings: Settings, project: string): ProjectOverride =>
  settings.projectSettingsOverrides[id<keyof Settings["projectSettingsOverrides"]>(project)] ?? {};

export async function projectSettings(connection: Pick<T3Connection, "call">, project: string): Promise<{ readonly mergeMethod: PullMergeMethod | null; readonly own: ProjectOverride; readonly general: Settings }> {
  const general = await connection.call(WS_METHODS.serverGetSettings, {});
  const own = overrideOf(general, project);
  return { mergeMethod: own.pullRequestMergeMethod ?? general.pullRequestMergeMethod ?? null, own, general };
}

type Change = { readonly [K in keyof ProjectOverride]?: ProjectOverride[K] | undefined };
/** A change that needs the present values reads them here, in its own turn. */
type ChangeOf = (own: ProjectOverride, general: Settings) => Change;

async function replace(connection: Pick<T3Connection, "call">, project: string, change: Change | ChangeOf): Promise<Settings> {
  const general = await connection.call(WS_METHODS.serverGetSettings, {});
  const own = overrideOf(general, project);
  const next = Object.fromEntries(Object.entries({ ...own, ...(typeof change === "function" ? change(own, general) : change) }).filter(([, value]) => value !== undefined)) as ProjectOverride;
  return connection.call(WS_METHODS.serverUpdateSettings, { patch: { projectSettingsOverrides: { [project]: Object.keys(next).length > 0 ? next : null } as Overrides } });
}

/** The last change of each project, for each connection. */
const last = new WeakMap<Pick<T3Connection, "call">, Map<string, Promise<unknown>>>();

/** T3 replaces the full set of a project, so this sends the other values again. `undefined` removes a value.
 * The changes of one project go one after the other: two at the same time would each send the old value of the other. */
export function changeProjectSettings(connection: Pick<T3Connection, "call">, project: string, change: Change | ChangeOf): Promise<Settings> {
  const projects = last.get(connection) ?? new Map<string, Promise<unknown>>();
  last.set(connection, projects);
  const turn = (projects.get(project) ?? Promise.resolve()).then(() => replace(connection, project, change));
  // A refused change does not stop the next one.
  projects.set(project, turn.catch(() => undefined));
  return turn;
}
