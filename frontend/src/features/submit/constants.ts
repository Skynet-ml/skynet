import type { ModelConfig } from "@/shared/types/api";
import type { MessageKey } from "@/shared/lib/generated/ui-catalog";
import { msg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { Database, Gauge, Lightbulb, type FillableIcon, Engine } from "@/shared/ui/icons";

import { WIZARD_STAGE_ORDER, type WizardStageId } from "./lib/wizard-steps";

export const emptyModelConfig = (): ModelConfig => ({
  name: "",
  token_source: "managed",
});

// Labels are thunks, not pre-resolved strings: `msg()` reads the active locale's
// catalog, which is delivered out of band and is empty at module-eval time on the
// server (frozen process-wide to the raw key) but populated in the browser —
// resolving eagerly here would hydrate-mismatch. Resolving per render keeps both
// sides inside the request, where the catalog is pinned.
// The wizard walks four fixed steps (see ./lib/wizard-steps). The step labels
// are new copy whose keys reach the generated catalog with the wizard v2 strings.
const STAGE_LABELS: Record<WizardStageId, () => string> = {
  task: () => msg("submit.v2.stage.task" as MessageKey),
  inputs: () => msg("submit.v2.stage.inputs" as MessageKey),
  optimizer: () => msg("submit.v2.stage.optimizer" as MessageKey),
  metric: () => msg("submit.v2.stage.metric" as MessageKey),
};

// The stepper and the setup draft dialog show the same icon for each step.
export const WIZARD_STAGE_ICONS: Record<WizardStageId, FillableIcon> = {
  task: Lightbulb,
  inputs: Database,
  optimizer: Engine,
  metric: Gauge,
};

export const WIZARD_STAGES: ReadonlyArray<{ id: WizardStageId; label: () => string }> =
  WIZARD_STAGE_ORDER.map((id) => ({ id, label: STAGE_LABELS[id] }));

/** Where a step starts its slide: forward comes from the side the reader moves to, back from the other. */
const slideFrom = (direction: number) => (direction > 0 === (getActiveDir() === "rtl") ? -80 : 80);

export const slideVariants = {
  enter: (direction: number) => ({ x: slideFrom(direction), opacity: 0, scale: 0.97 }),
  // A visited step waits, hidden, where its last move left it, so each entrance names its own start.
  center: (direction: number) => ({ x: [slideFrom(direction), 0], opacity: [0, 1], scale: [0.97, 1] }),
};
