/**
 * What a project keeps in T3 for its chats: the command that runs when a chat with a worktree is done,
 * and the model of a new chat. T3 runs the command on its own server, so the caller gives only a command
 * that the user saved.
 */
import type { Context } from "./context.ts";
import { fromModelSelection, toModelSelection } from "./ids.ts";
import { inOrder } from "./in-order.ts";
import { projectFor } from "./project.ts";
import { changeProjectSettings, overrideOf } from "./project-settings.ts";
import { id, WS_METHODS, type RpcSuccess } from "./t3.ts";
import { LocalChatError, type ProjectsApi, type SettleAction } from "./types.ts";
import { requireModel } from "./writing-rules.ts";

type ActionsApi = Pick<ProjectsApi, "settleActions" | "setSettleAction" | "defaultModel" | "setDefaultModel">;
type Script = RpcSuccess<typeof WS_METHODS.serverGetSettings>["defaultProjectScripts"][number];

const settles = (script: Script) => script.runOnSettle === true;
const plain = (scripts: readonly Script[]) => scripts.filter((script) => !settles(script));

function toAction(scripts: readonly Script[] | undefined): SettleAction | null {
  const script = scripts?.find(settles);
  return script ? { id: script.id, name: script.name, command: script.command } : null;
}

function toScript(action: SettleAction): Script {
  const ok = (value: unknown, max: number) => typeof value === "string" && value.trim() !== "" && value.length <= max && !value.includes("\0");
  // T3 takes an id of 24 characters or less.
  if (!/^[a-z0-9][a-z0-9-]{0,23}$/.test(String(action?.id)) || !ok(action.name, 80) || !ok(action.command, 4000)) throw new LocalChatError("invalid", "The action is not valid.");
  return { id: id(action.id), name: id(action.name.trim()), command: id(action.command.trim()), icon: "configure", runOnWorktreeCreate: false, runOnSettle: true };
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

  return {
    async settleActions(folder) {
      const { settings, override } = await own(folder);
      return { project: toAction(override.defaultProjectScripts), everywhere: toAction(settings.defaultProjectScripts) };
    },

    async setSettleAction({ folder, action }) {
      const added = action === null ? [] : [toScript(action)];
      if (folder === undefined) {
        return ordered(async () => {
          const scripts = [...plain((await read()).defaultProjectScripts), ...added];
          await connection.call(WS_METHODS.serverUpdateSettings, { patch: { defaultProjectScripts: scripts } });
        });
      }
      const project = await projectFor(context, folder);
      await changeProjectSettings(connection, project, (own, { defaultProjectScripts: general }) => {
        // A list of the project hides the general one in T3, so the general scripts go into it too.
        const others = plain(own.defaultProjectScripts ?? general);
        // Without a command of its own, the project follows the general list again.
        const same = !added.length && JSON.stringify(others) === JSON.stringify(plain(general));
        return { defaultProjectScripts: same ? undefined : [...others, ...added] };
      });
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
