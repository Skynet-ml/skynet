/** Review guides: an agent reads a pull request in a temporary copy and writes the order to review it in. Off by default. */
import type { Context } from "./context.ts";
import { fromModelSelection, toModelSelection } from "./ids.ts";
import { id, WS_METHODS, type RpcInput } from "./t3.ts";
import { LocalChatError, type PullAddress, type ReviewGuideSettings, type ReviewGuidesApi } from "./types.ts";

const MAX_INSTRUCTIONS = 20_000;
type Ref = RpcInput<typeof WS_METHODS.pullRequestsReviewGuide>;

function toRef({ project, host, repository, number }: PullAddress): Ref {
  if (typeof project !== "string" || !project || typeof repository !== "string" || !repository || !Number.isSafeInteger(number) || number < 1) {
    throw new LocalChatError("invalid", "The pull request needs a project, a repository and a number.");
  }
  return { projectId: id<Ref["projectId"]>(project), host, repository, number };
}

export function createReviewGuides({ connection }: Context): ReviewGuidesApi {
  const toSettings = (settings: { readonly reviewGuidesEnabled: boolean; readonly reviewGuideModelSelection: Parameters<typeof fromModelSelection>[0] | null; readonly reviewGuideInstructions: string }): ReviewGuideSettings => ({
    enabled: settings.reviewGuidesEnabled,
    model: settings.reviewGuideModelSelection ? fromModelSelection(settings.reviewGuideModelSelection) : null,
    instructions: settings.reviewGuideInstructions,
  });

  return {
    async get(pull) {
      const { guide, run, currentHeadSha } = await connection.call(WS_METHODS.pullRequestsReviewGuide, toRef(pull));
      return {
        guide: guide && {
          head: guide.headSha,
          writtenAt: guide.generatedAt,
          model: fromModelSelection(guide.modelSelection),
          stops: guide.stops.map((stop) => ({
            ...stop,
            excerpts: stop.excerpts.map((excerpt) => ({ ...excerpt, caption: excerpt.caption || null })),
            files: stop.files.map((file) => ({ path: file.path, note: file.note || null })),
          })),
        },
        run:
          run &&
          (run._tag === "Running"
            ? { status: "running", head: run.headSha, startedAt: run.startedAt }
            : { status: "failed", head: run.headSha, detail: run.detail }),
        head: currentHeadSha,
      };
    },

    async write(pull) {
      await connection.call(WS_METHODS.pullRequestsGenerateReviewGuide, toRef(pull));
    },

    settings: async () => toSettings(await connection.call(WS_METHODS.serverGetSettings, {})),

    async changeSettings({ enabled, model, instructions }) {
      if (enabled !== undefined && typeof enabled !== "boolean") throw new LocalChatError("invalid", "enabled is true or false.");
      if (instructions !== undefined && (typeof instructions !== "string" || instructions.length > MAX_INSTRUCTIONS)) {
        throw new LocalChatError("invalid", "The instructions are a text of 20,000 characters or less.");
      }
      if (model && (typeof model.account !== "string" || !model.account || typeof model.model !== "string" || !model.model)) {
        throw new LocalChatError("invalid", "The model needs an account and a model id.");
      }
      const patch = {
        ...(enabled !== undefined ? { reviewGuidesEnabled: enabled } : {}),
        ...(model !== undefined ? { reviewGuideModelSelection: model && toModelSelection(model) } : {}),
        ...(instructions !== undefined ? { reviewGuideInstructions: instructions } : {}),
      };
      return toSettings(await connection.call(WS_METHODS.serverUpdateSettings, { patch }));
    },
  };
}
