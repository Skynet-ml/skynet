/** "agent" starts a chat that looks into the problem; "feedback" goes to the Skynet team. */
export type HelpKind = "agent" | "feedback";

/** One thing that goes with the user's words. The user can read all of it first. */
export interface HelpAttachment {
  id: string;
  label: string;
  /** The exact text that is sent. */
  content: string;
  /** Selected when the dialog opens. */
  included: boolean;
}

export type SendState =
  | { status: "idle" }
  | { status: "sending" }
  | { status: "failed"; reason: string }
  /** `reference` is a code that the user can quote later. */
  | { status: "sent"; reference: string };
