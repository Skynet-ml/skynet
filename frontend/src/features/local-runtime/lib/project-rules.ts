import { engineCall, engineStatus } from "@/features/local-engine";
import type { ProjectRulesState } from "@/features/local-engine/types";
import { engineReady } from "./engine-accounts";

/** The rules of a project changed. */
export const PROJECT_RULES_CHANGED_EVENT = "skynet:project-rules-changed";

/**
 * The rules of a project, or null when the engine is off: the general settings then count.
 * It throws when the engine cannot say, because the project can still have a stricter rule.
 */
export async function readProjectRules(folder: string): Promise<ProjectRulesState | null> {
  if (await engineReady()) return engineCall<ProjectRulesState>("projectRules", "get", folder);
  if ((await engineStatus()).state === "starting") throw new Error("The engine starts.");
  return null;
}
