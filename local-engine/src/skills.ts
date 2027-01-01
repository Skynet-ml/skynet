/** The skills that no agent may use. T3 knows a skill by its name, whichever CLI has it. */
import type { Context } from "./context.ts";
import { changeProjectSettings, projectSettings } from "./project-settings.ts";
import { projectFor } from "./project.ts";
import { id, WS_METHODS } from "./t3.ts";
import { LocalChatError, type SkillsApi } from "./types.ts";

const MAX_NAME = 200;
const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();

function skillName(name: string): string {
  const skill = name.trim();
  if (!skill || skill.length > MAX_NAME || /\p{Cc}/u.test(skill)) {
    throw new LocalChatError("invalid", `A skill name is one line of 1 to ${MAX_NAME} characters.`);
  }
  return skill;
}

export function createSkills(context: Context): SkillsApi {
  const { connection, shell } = context;
  const disabled = async () => [...(await connection.call(WS_METHODS.serverGetSettings, {})).disabledSkills];
  // T3 takes the whole list, so two switches at once must not start from the same one.
  let last: Promise<unknown> = Promise.resolve();

  async function change(name: string, enabled: boolean): Promise<string[]> {
    const old = await disabled();
    if (old.some((each) => same(each, name)) === !enabled) return old;
    const disabledSkills = enabled ? old.filter((each) => !same(each, name)) : [...old, name];
    await connection.call(WS_METHODS.serverUpdateSettings, { patch: { disabledSkills } });
    const now = await disabled();
    if (now.some((each) => same(each, name)) === enabled) {
      throw new LocalChatError("refused", "A rule of this computer sets the skills.");
    }
    return now;
  }

  /** T3 stores "is off", the screens ask "is on". */
  async function folderSwitches(project: string): Promise<Record<string, boolean>> {
    const { own } = await projectSettings(connection, project);
    return Object.fromEntries(Object.entries(own.disabledSkills ?? {}).map(([name, off]) => [name, !off]));
  }

  async function changeFolder(folder: string, name: string, on: boolean | null): Promise<Record<string, boolean>> {
    const project = await projectFor(context, folder);
    await changeProjectSettings(connection, project, (own) => {
      const next = Object.fromEntries(Object.entries(own.disabledSkills ?? {}).filter(([each]) => !same(each, name)));
      if (on !== null) next[name] = !on;
      return { disabledSkills: Object.keys(next).length > 0 ? next : undefined };
    });
    return folderSwitches(project);
  }

  async function ofFolder(folder: string): Promise<Record<string, boolean>> {
    await shell.ready();
    const project = shell.projectIdForFolder(folder);
    return project === undefined ? {} : folderSwitches(project);
  }

  return {
    async list(account, folder) {
      const { providers, settings } = await connection.call(WS_METHODS.serverGetConfig, {});
      const provider = providers.find((entry) => entry.instanceId === account);
      if (!provider) throw new LocalChatError("not_found", `There is no account ${account}.`);
      // T3 scans the folder only when its last scan is old or not complete.
      const scan = folder
        ? (await connection.call(WS_METHODS.serverRefreshProviders, { instanceId: id(account), cwd: folder, workspaceSnapshotsOnDemand: true }))
            .providers.find((entry) => entry.instanceId === account)
            ?.workspaceSnapshots?.find((snapshot) => snapshot.cwd === folder)
        : undefined;
      const on = new Map(settings.disabledSkills.map((name) => [name.toLowerCase(), false]));
      for (const [name, value] of Object.entries(folder ? await ofFolder(folder) : {})) on.set(name.toLowerCase(), value);
      // A skill that only the agent may call is not for the message box.
      const skills = (scan?.skills ?? provider.skills).filter(({ name, enabled, userInvocable }) => enabled && userInvocable !== false && on.get(name.toLowerCase()) !== false);
      return skills.filter(({ name }, index) => skills.findIndex((skill) => skill.name === name) === index).map(({ name, displayName, shortDescription, description, scope }) => ({
        name,
        label: displayName ?? name,
        description: shortDescription ?? description ?? "",
        scope: scope ?? null,
      }));
    },
    disabled,
    ofFolder,
    async setOfFolder({ folder, name, on }) {
      const skill = skillName(name);
      const turn = last.then(() => changeFolder(folder, skill, on));
      last = turn.catch(() => undefined);
      return turn;
    },
    async setEnabled(name, enabled) {
      const skill = skillName(name);
      const turn = last.then(() => change(skill, enabled));
      last = turn.catch(() => undefined);
      return turn;
    },
  };
}
