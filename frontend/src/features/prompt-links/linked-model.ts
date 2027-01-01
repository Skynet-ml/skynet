import { cliModelName, hostCliProvider, runCliLabel } from "@/shared/lib/cli-providers";
import { modelDisplayName } from "@/shared/lib/model-provider";
import type { PromptLinkContext } from "./types";

type ModelNames = Pick<PromptLinkContext, "cli" | "model">;

/** The names of a model in a link: the CLI and the model, as the model menu shows them. */
export function linkModelNames(model: string | null | undefined): ModelNames {
  if (!model) return {};
  const cli = hostCliProvider(model);
  return { cli: cli ? runCliLabel(cli) : undefined, model: cliModelName(model, modelDisplayName(model)) };
}

/** The listed model that a link names, or null. A link with only a CLI takes the first model of that CLI. */
export function linkedModel(models: ReadonlyArray<{ value: string }>, link: ModelNames): string | null {
  return (
    models.find(({ value }) => {
      const names = linkModelNames(value);
      return names.cli === link.cli && (!link.model || names.model === link.model);
    })?.value ?? null
  );
}
