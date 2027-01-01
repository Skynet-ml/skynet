import type { ServerProvider } from "./t3.ts";

/** Whether the CLI has a plan mode. `null`: an ACP CLI that did not tell its modes yet, or that has none. */
export function hasPlanMode(provider: ServerProvider): boolean | null {
  if (provider.showInteractionModeToggle !== undefined) return provider.showInteractionModeToggle;
  const modes = provider.models.flatMap((model) =>
    (model.capabilities?.optionDescriptors ?? []).flatMap((option) => (option.role === "mode" && option.type === "select" ? option.options : [])),
  );
  if (modes.length === 0) return null;
  // The same rule as T3's ACP adapter: the part after `#` is `plan` or `architect`.
  return modes.some(({ id }) => ["plan", "architect"].includes(id.slice(id.lastIndexOf("#") + 1)));
}
