/** The user's own model APIs for short texts (`TextGeneratorInfo` in the adapter): the known services, names and logos. */
import type { TextGeneratorInfo } from "@/features/local-engine/types";
import type { CatalogModel } from "@/shared/types/api";
import { nameOwnKeyRow } from "./local-models";

export type TextService = "openai" | "openrouter" | "anthropic" | "custom";

/** The services of T3's list. `custom` is any other API that speaks OpenAI's language, for example one on this Mac. */
export const TEXT_SERVICES: Readonly<
  Record<TextService, { readonly name: string | null; readonly kind: TextGeneratorInfo["kind"]; readonly url: string }>
> = {
  openai: { name: "OpenAI", kind: "openaiCompatible", url: "https://api.openai.com/v1" },
  openrouter: { name: "OpenRouter", kind: "openaiCompatible", url: "https://openrouter.ai/api/v1" },
  anthropic: { name: "Anthropic", kind: "anthropic", url: "https://api.anthropic.com/v1" },
  custom: { name: null, kind: "openaiCompatible", url: "" },
};

/** The known service at this address, or else `custom`. */
export function serviceOf({ kind, url }: Pick<TextGeneratorInfo, "kind" | "url">): TextService {
  const address = url.replace(/\/+$/, "");
  const known = Object.entries(TEXT_SERVICES).find(([, each]) => each.kind === kind && each.url === address);
  return (known?.[0] as TextService | undefined) ?? "custom";
}

/** The user's name for it, or else the name of its service, or else its host. */
export function textGeneratorName(generator: Pick<TextGeneratorInfo, "name" | "kind" | "url">): string {
  return (
    generator.name ||
    TEXT_SERVICES[serviceOf(generator)].name ||
    (URL.canParse(generator.url) ? new URL(generator.url).host : generator.url)
  );
}

/** The menu rows of one generator, in its own group. */
export function textGeneratorRows(
  generator: TextGeneratorInfo,
  models: TextGeneratorInfo["models"] = generator.models,
): CatalogModel[] {
  return models.map(({ id, name }) =>
    nameOwnKeyRow(
      {
        value: `${generator.id}/${id}`,
        label: name,
        display_name: name,
        provider: generator.id,
        // One group for each generator, also when two have the same service.
        byok_provider: generator.id,
        supports_thinking: false,
        reasoning_efforts: [],
        supports_vision: false,
        available: true,
        featured: true,
        is_default: false,
      },
      textGeneratorName(generator),
      serviceOf(generator),
    ),
  );
}
