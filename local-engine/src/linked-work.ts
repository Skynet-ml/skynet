/**
 * The scheduled tasks and the old CLI sessions of a linked computer. T3 keeps both on the computer that has them,
 * so each call goes to the engine there, over the session of `linked-engine.ts`. It needs a link with full access.
 */
import type { Context } from "./context.ts";
import { toSummary } from "./ids.ts";
import { createImport } from "./import.ts";
import { linkedChatId, linkedEngines, linkedProblem, readLinkedChatId, type LinkedEngine } from "./linked-engine.ts";
import { createModels } from "./models.ts";
import { createProviders } from "./providers.ts";
import { createSchedules } from "./schedules.ts";
import { LocalChatError, type ImportApi, type LinkedImportApi, type LinkedSchedulesApi, type ScheduledTaskInfo, type ScheduledTaskList } from "./types.ts";
import { createWorktrees } from "./worktrees.ts";

/** The connection to the computer broke, so nobody knows if it did the work. */
const broken = (error: unknown) => (error instanceof LocalChatError && error.code === "disconnected" ? linkedProblem("offline", error) : error);

function createReach({ connection, shell }: Context) {
  return async (environmentId: string): Promise<LinkedEngine> => {
    if (!environmentId) throw new LocalChatError("invalid", "The id is empty.");
    await shell.ready();
    return linkedEngines(connection).open(environmentId);
  };
}

function createOn(reach: (environmentId: string) => Promise<LinkedEngine>) {
  return async <T>(environmentId: string, work: (engine: LinkedEngine) => Promise<T>): Promise<T> => {
    const engine = await reach(environmentId);
    try {
      await engine.shell.ready();
      return await work(engine);
    } catch (error) {
      throw broken(error);
    }
  };
}

/** The ids of its chats get the form that `movedChat` takes. */
const toLinked = (environmentId: string, task: ScheduledTaskInfo): ScheduledTaskInfo => ({
  ...task,
  chatId: task.chatId && linkedChatId(environmentId, task.chatId),
  createdInChatId: task.createdInChatId && linkedChatId(environmentId, task.createdInChatId),
});

/** A new project can be made only on the computer itself. A wrong path must not make one there. */
function requireProject({ shell }: LinkedEngine, folder: string): void {
  const projectId = shell.projectIdForFolder(folder);
  if (projectId === undefined || shell.noProject(projectId)) throw new LocalChatError("invalid", "The linked computer has no project in this folder.", { reason: "no_project" });
}

export function createLinkedSchedules(context: Context): LinkedSchedulesApi {
  const reach = createReach(context);
  const on = createOn(reach);
  /** A task can continue a chat whose import is not complete, and that chat can still have full access. */
  const checkChat = async (environmentId: string, engine: LinkedEngine, taskId: string) => {
    if (!engine.pending) return;
    let stop = () => {};
    const { tasks } = await new Promise<ScheduledTaskList>((resolve, reject) => void (stop = api.watch(environmentId, resolve, reject))).finally(() => stop());
    const chatId = tasks.find(({ id }) => id === taskId)?.chatId;
    const linked = chatId ? readLinkedChatId(chatId) : null;
    if (linked) await engine.pending.check(linked.threadId);
  };
  const api: LinkedSchedulesApi = {
    watch(environmentId, onChange, onError) {
      let ended = false;
      const stops: Array<() => void> = [];
      const stop = () => {
        ended = true;
        for (const each of stops.splice(0)) each();
      };
      const fail = (error: unknown) => {
        if (ended) return;
        stop();
        const known = broken(error);
        onError(known instanceof LocalChatError ? known : new LocalChatError("refused", "The scheduled tasks could not be read.", { cause: known }));
      };
      reach(environmentId).then((engine) => {
        if (ended) return;
        // The next use of the link makes a new session, so this one tells at once that it ended.
        stops.push(engine.connection.onState((state) => state !== "connected" && fail(linkedProblem(state === "closed" ? "not_linked" : "offline"))));
        if (engine.connection.state !== "connected") return fail(linkedProblem("offline"));
        stops.push(createSchedules(engine).watch(({ tasks, timeZone }) => !ended && onChange({ tasks: tasks.map((task) => toLinked(environmentId, task)), timeZone }), fail));
        if (ended) stop();
      }).catch(fail);
      return stop;
    },

    save: (environmentId, input) =>
      on(environmentId, async (engine) => {
        requireProject(engine, input.folder);
        const { workspace } = input;
        if (workspace.type === "existing_worktree" && !(await createWorktrees(engine).listRefs(input.folder)).some(({ worktreePath }) => worktreePath === workspace.worktreePath))
          throw new LocalChatError("invalid", "The worktree does not belong to the project of the linked computer.", { reason: "no_worktree" });
        let chatId: string | null = null;
        if (input.chatId !== null) {
          const linked = readLinkedChatId(input.chatId);
          if (linked?.environmentId !== environmentId) throw new LocalChatError("invalid", "The chat is not on the linked computer.");
          chatId = linked.threadId;
          await engine.pending?.check(chatId);
        }
        return toLinked(environmentId, await createSchedules(engine).save({ ...input, chatId }));
      }),
    setEnabled: (environmentId, taskId, enabled) =>
      on(environmentId, async (engine) => {
        if (enabled) await checkChat(environmentId, engine, taskId);
        return createSchedules(engine).setEnabled(taskId, enabled);
      }),
    runNow: (environmentId, taskId) =>
      on(environmentId, async (engine) => {
        await checkChat(environmentId, engine, taskId);
        return createSchedules(engine).runNow(taskId);
      }),
    remove: (environmentId, taskId) => on(environmentId, (engine) => createSchedules(engine).remove(taskId)),
    rotateWebhook: (environmentId, taskId) => on(environmentId, async (engine) => toLinked(environmentId, await createSchedules(engine).rotateWebhook(taskId))),
    deliveries: (environmentId, taskId) => on(environmentId, (engine) => createSchedules(engine).deliveries(taskId)),
    delivery: (environmentId, taskId, deliveryId) => on(environmentId, (engine) => createSchedules(engine).delivery(taskId, deliveryId)),

    choices: (environmentId) =>
      on(environmentId, async (engine) => {
        const { shell } = engine;
        const [clis, accounts] = await Promise.all([createModels(engine).listClis(), createProviders(engine).list()]);
        return {
          clis,
          accounts,
          folders: shell.folders().filter((project) => !shell.noProject(project.id)).map(({ path }) => path).sort(),
          chats: [...shell.threads()]
            .filter(({ archivedAt, lineage }) => archivedAt === null && lineage.relationshipToParent !== "subagent" && lineage.sideChat !== true && lineage.workflowStep !== true)
            .map((thread) => toSummary(thread, shell.folderPath(thread.projectId)))
            .map(({ id, title, folder, model }) => ({ id: linkedChatId(environmentId, id), title, folder, model })),
        };
      }),
    branches: (environmentId, folder) =>
      on(environmentId, async (engine) => {
        requireProject(engine, folder);
        return createWorktrees(engine).listRefs(folder);
      }),
  };
  return api;
}

export function createLinkedImport(context: Context): LinkedImportApi {
  const on = createOn(createReach(context));
  /** An import takes ids of the last scan, which belongs to one session. */
  const imports = new WeakMap<LinkedEngine, ImportApi>();
  const importOf = (engine: LinkedEngine): ImportApi => {
    let api = imports.get(engine);
    if (!api) imports.set(engine, (api = createImport(engine, engine.pending)));
    return api;
  };
  return {
    scan: (environmentId) => on(environmentId, (engine) => importOf(engine).scan()),
    import: (environmentId, sessionIds) =>
      on(environmentId, async (engine) => {
        // An import that broke is tried again at once, and not only at the next use of the link.
        const results = await importOf(engine).import(sessionIds).finally(() => linkedEngines(context.connection).recover());
        return results.map((result) => ({ ...result, chatId: result.chatId && linkedChatId(environmentId, result.chatId) }));
      }),
  };
}
