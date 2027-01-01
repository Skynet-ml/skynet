/**
 * What a project keeps in T3 for its chats: the commands that run in a new worktree and when
 * a chat with a worktree is done, and the model of a new chat. T3 runs a command on its own server, so the caller gives only a command
 * that the user saved.
 */
import type { Context } from "./context.ts";
import { fromModelSelection, toModelSelection } from "./ids.ts";
import { inOrder } from "./in-order.ts";
import { projectFor } from "./project.ts";
import { changeProjectSettings, overrideOf } from "./project-settings.ts";
import { id, WS_METHODS, type RpcSuccess } from "./t3.ts";
import { LocalChatError, type ProjectsApi, type SettleAction, type SetupAction } from "./types.ts";
import { requireModel } from "./writing-rules.ts";

type ActionsApi = Pick<ProjectsApi, "settleActions" | "setSettleAction" | "setupActions" | "setSetupAction" | "defaultModel" | "setDefaultModel">;
type Script = RpcSuccess<typeof WS_METHODS.serverGetSettings>["defaultProjectScripts"][number];
type Role = "setup" | "settle";

const has = (script: Script, role: Role) => (role === "setup" ? script.runOnWorktreeCreate : script.runOnSettle === true);
const other = (role: Role): Role => (role === "setup" ? "settle" : "setup");

/** The scripts without the one of this role. A script that also has the other role stays for that one. */
const without = (scripts: readonly Script[], role: Role): Script[] =>
  scripts.flatMap((script) => {
    if (!has(script, role)) return [script];
    if (!has(script, other(role))) return [];
    return [role === "setup" ? { ...script, runOnWorktreeCreate: false } : { ...script, runOnSettle: false }];
  });

const plain = ({ id: scriptId, name, command }: Script): SettleAction => ({ id: scriptId, name, command });
const setup = (script: Script): SetupAction => ({ ...plain(script), waits: script.async === false });

function toScript(action: SettleAction, role: Role, others: readonly Script[]): Script {
  const ok = (value: unknown, max: number) => typeof value === "string" && value.trim() !== "" && value.length <= max && !value.includes("\0");
  // T3 takes an id of 24 characters or less.
  if (!/^[a-z0-9][a-z0-9-]{0,23}$/.test(String(action?.id)) || !ok(action.name, 80) || !ok(action.command, 4000)) throw new LocalChatError("invalid", "The action is not valid.");
  // A script that keeps its other role keeps its id too.
  const taken = others.some((script) => script.id === action.id);
  return {
    id: id(taken ? `${action.id.slice(0, 17)}-${role}` : action.id),
    name: id(action.name.trim()),
    command: id(action.command.trim()),
    icon: "configure",
    runOnWorktreeCreate: role === "setup",
    ...(role === "settle" ? { runOnSettle: true } : {}),
  };
}

/** The list of a project after a general command changed. The project's own command stays, and only the copy changes. */
function followGeneral(mine: readonly Script[] | undefined, old: string | undefined, next: Script | undefined, role: Role, general: readonly Script[]): { defaultProjectScripts?: readonly Script[] | undefined } {
  if (!mine || JSON.stringify(mine.find((script) => has(script, role))) !== old) return {};
  const others = without(mine, role);
  const list = next && !others.some((script) => script.id === next.id) ? [...others, next] : others;
  return { defaultProjectScripts: JSON.stringify(list) === JSON.stringify(general) ? undefined : list };
}

export function createProjectActions(context: Context): ActionsApi {
  const { connection, shell } = context;
  const ordered = inOrder();
  const read = () => connection.call(WS_METHODS.serverGetSettings, {});

  /** A read makes no project: a folder without chats has nothing of its own. */
  async function own(folder: string) {
    await shell.ready();
    const project = shell.projectIdForFolder(folder.replace(/(?<=.)\/+$/, ""));
    const settings = await read();
    return { settings, override: project === undefined ? {} : overrideOf(settings, project) };
  }

  async function actions<T>(folder: string, role: Role, show: (script: Script) => T) {
    const { settings, override } = await own(folder);
    const general = settings.defaultProjectScripts.find((script) => has(script, role));
    const mine = override.defaultProjectScripts?.find((script) => has(script, role));
    // The list of a project also holds copies of the general scripts. Such a copy is not its own command.
    const copied = JSON.stringify(mine) === JSON.stringify(general);
    return { project: mine && !copied ? show(mine) : null, everywhere: general ? show(general) : null };
  }

  async function setAction(folder: string | undefined, role: Role, make: ((others: readonly Script[]) => Script) | null) {
    if (folder === undefined) {
      return ordered(async () => {
        const before = (await read()).defaultProjectScripts;
        const others = without(before, role);
        const next = make ? make(others) : undefined;
        const { projectSettingsOverrides } = await connection.call(WS_METHODS.serverUpdateSettings, { patch: { defaultProjectScripts: next ? [...others, next] : others } });
        // T3 never changes the copies in the lists of the projects, and runs the old command there.
        const old = JSON.stringify(before.find((script) => has(script, role)));
        for (const [project, { defaultProjectScripts: list }] of Object.entries(projectSettingsOverrides)) {
          if (list) await changeProjectSettings(connection, project, (mine, { defaultProjectScripts: general }) => followGeneral(mine.defaultProjectScripts, old, next, role, general));
        }
      });
    }
    make?.([]);
    await changeProjectSettings(connection, await projectFor(context, folder), (mine, { defaultProjectScripts: general }) => {
      // A list of the project hides the general one in T3, so the general scripts go into it too.
      const others = without(mine.defaultProjectScripts ?? general, role);
      if (make) return { defaultProjectScripts: [...others, make(others)] };
      // Without a command of its own, the project follows the general list again.
      if (JSON.stringify(others) === JSON.stringify(without(general, role))) return { defaultProjectScripts: undefined };
      const shared = general.find((script) => has(script, role));
      return { defaultProjectScripts: shared && !others.some((script) => script.id === shared.id) ? [...others, shared] : others };
    });
  }

  return {
    settleActions: (folder) => actions(folder, "settle", plain),
    setupActions: (folder) => actions(folder, "setup", setup),

    async setSettleAction({ folder, action }) {
      await setAction(folder, "settle", action && ((others) => toScript(action, "settle", others)));
    },

    async setSetupAction({ folder, action }) {
      if (action && typeof action.waits !== "boolean") throw new LocalChatError("invalid", "The action is not valid.");
      await setAction(folder, "setup", action && ((others) => ({ ...toScript(action, "setup", others), ...(action.waits ? { async: false } : {}) })));
    },

    async defaultModel(folder) {
      const model = (await own(folder)).override.defaultModelSelection;
      return model ? fromModelSelection(model) : null;
    },

    async setDefaultModel({ folder, model }) {
      const selection = model === null ? undefined : toModelSelection(requireModel(model));
      await changeProjectSettings(connection, await projectFor(context, folder), { defaultModelSelection: selection });
    },
  };
}
