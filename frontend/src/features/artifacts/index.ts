/** Artifacts (SKY-1048): the right pane's tabs, the viewer and the chat's open channel. */

export { ArtifactDialog, PaneHost } from "./components/PaneHost";
export { cardKey, useChatCard } from "./components/VersionSwitcher";
export { kindLabel, titleDir } from "./components/ArtifactHeader";
export { HardeningViewFrame } from "./components/ArtifactPane";
export { JobStatusIcon, jobReasonLabel, jobStatusLabel, jobTitle } from "./components/JobsTab";
export { HardeningVerdictBar } from "./components/HardeningVerdictBar";
export {
  endArtifactDraft,
  openArtifact,
  publishArtifactDraft,
} from "./hooks/use-artifacts";
export { openArtifactJob, refreshArtifactJobs, useJobsPaneListening } from "./hooks/use-artifact-jobs";
export { useArtifactsEnabled } from "./hooks/use-artifacts-enabled";
export { getArtifactJob, setArtifactBudget, stopArtifactJob } from "./lib/api";
export {
  ARTIFACT_BUDGET_EVENT,
  ARTIFACT_QUESTION_CLOSE_EVENT,
  ARTIFACT_QUESTION_EVENT,
  type ArtifactBudgetRequest,
  type ArtifactQuestion,
  detailRows,
} from "./lib/bridge-protocol";
export { isArtifactKind, type ArtifactKind } from "./lib/types";
