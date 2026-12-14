/**
 * The screens inside each wizard step. The wizard never scrolls: every step is
 * split into screens that each fit the viewport, and the Back/Continue arrows
 * walk them in order before crossing into the next step.
 */
import type { WizardStepId, WizardV2State } from "./wizard-v2";

export type WizardPageId =
  | "brief"
  | "artifact"
  | "source"
  | "plan"
  | "optimizer"
  | "models"
  | "budget"
  | "metric"
  | "harden"
  | "overview";

const OPTIMIZER_SCREENS: readonly WizardPageId[] = ["optimizer", "models", "budget"];

/**
 * Standard picks the engine on one screen, with the models taken from the
 * defaults, then the budget on its own screen; Expert walks the engine,
 * models and budget screens.
 * Guided skips the step, and when it must show it (the defaults can't run) it
 * gets Expert's screens so every choice is in reach.
 */
function optimizerPages(state: WizardV2State): readonly WizardPageId[] {
  if (!state.inputs.mode) return ["optimizer"];
  return state.level === "standard" ? ["plan", "budget"] : OPTIMIZER_SCREENS;
}

/** The optimizer step's title (a question) for the screen on view. */
export function optimizerTitleKey(screen: WizardPageId | undefined): string {
  if (screen === "models") return "submit.v2.optimizer.models.title";
  if (screen === "budget") return "submit.v2.optimizer.budget.question";
  return "submit.v2.optimizer.title";
}

/** The screens of one step, in order. Screens that need earlier answers appear once they exist. */
export function stepPages(step: WizardStepId, state: WizardV2State): readonly WizardPageId[] {
  switch (step) {
    case "task":
      return ["brief", "artifact"];
    case "inputs":
      return ["source"];
    case "optimizer":
      return optimizerPages(state);
    case "metric":
      // Hardening attacks the metric right after the code, before anything runs it.
      // The setup check runs on the server at submit, so there is no check screen.
      return ["metric", "harden", "overview"];
  }
}
