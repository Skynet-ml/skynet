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
  /** The pull request to work on. Then the text can be empty, and the link names no repository or model. */
  pull?: { url: string; name: string };
  /** The chat that gets the text, in place of a new chat. */
  chat?: string;
}

/** What opens when the user says yes. `text` is the exact draft. */
export type LinkTarget =
  | { kind: "new"; text: string }
  /** An empty text only opens the chat. */
  | { kind: "chat"; text: string; id: string; title: string }
  /** A new chat in a worktree with the code of the pull request. */
  | { kind: "checkout"; text: string; folder: string };

export type PromptLinkError = "too_long" | "only_hidden" | "no_text" | "bad_repo" | "bad_pull" | "no_chat" | "failed";
