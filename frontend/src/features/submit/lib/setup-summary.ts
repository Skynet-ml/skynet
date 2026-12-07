/**
 * The chat setup's summary for its card in the chat and the launch approval
 * (SKY-1164). The wizard builds it from its own state, because the chat panel
 * renders outside the wizard's context.
 */
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { countDoneSteps, type WizardStageId } from "./wizard-steps.ts";

/** What the wizard knows when it builds the summary. */
export interface SetupSummaryInput {
  /** The server holds a draft for this chat. */
  stored: boolean;
  /** The chat's draft has not loaded yet. */
  syncing: boolean;
  title: string;
  steps: readonly WizardStageId[];
  /** The step on view. */
  current: WizardStageId;
  stepIssue: (step: WizardStageId) => string | null;
  maxCostCents: number | null;
  budgetUncapped: boolean;
}

/**
 * Build the summary, or null when the chat has no saved setup to show.
 *
 * Args:
 *   input: The wizard's state, steps, budget and draft status.
 *
 * Returns:
 *   The title, the stepper's done count, the step count and the budget, or
 *   null while the draft loads or when the chat has no saved draft.
 */
export function setupSummaryOf(input: SetupSummaryInput): {
  title: string;
  done: number;
  total: number;
  budgetCents: number | null;
  budgetUncapped: boolean;
} | null {
  // While the draft loads, the numbers would be the blank setup's; with no
  // saved draft there is no setup to launch.
  if (input.syncing || !input.stored) return null;
  return {
    title: input.title.trim(),
    done: countDoneSteps(input.steps, input.current, input.stepIssue),
    total: input.steps.length,
    budgetCents: input.budgetUncapped ? null : input.maxCostCents,
    budgetUncapped: input.budgetUncapped,
  };
}
