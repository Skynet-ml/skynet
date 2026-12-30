/** What a link can carry beside the text. */
export interface PromptLinkContext {
  /** `owner/name` on GitHub. */
  repo?: string;
  /** The CLI or provider name, then the model name, as the model menu shows them. */
  cli?: string;
  model?: string;
}

export interface LinkedPrompt extends PromptLinkContext {
  text: string;
  /** Characters that a person cannot see and a model can read. They are already removed. */
  hidden: number;
}

export type PromptLinkError = "too_long" | "only_hidden" | "no_text" | "bad_repo";
