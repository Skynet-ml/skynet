/** Artifacts (SKY-1048): the right pane's tabs, the viewer and the chat's open channel. */

export { PaneHost, type FilePickerProps } from "./components/PaneHost";
export { ArtifactDialog } from "./tabs/artifact-tab";
export { ChatSetupContext } from "./tabs/setup-tab";
export { clickDatasetLink, datasetHref, openDatasetTab } from "./tabs/data-tab";
export { libraryHref } from "./tabs/library-tab";
export {
  openPaneTab,
  PANE_TAB_OPEN_EVENT,
  paneTabAction,
  paneTabsSnapshot,
  parsePaneTabs,
  requestSetupLaunch,
  SETUP_LAUNCH_EVENT,
  type OpenTab,
  type PaneTabs,
  type PaneTabsSnapshot,
  type TabKind,
  type TabRequest,
  type TabView,
} from "./tabs/registry";
export { cardKey } from "./components/VersionSwitcher";
export { kindLabel, titleDir } from "./components/ArtifactHeader";
export { HardeningViewFrame } from "./components/ArtifactPane";
export { JobStatusIcon, jobReasonLabel, jobStatusLabel, jobTitle } from "./components/JobsTab";
export { HardeningVerdictBar } from "./components/HardeningVerdictBar";
export { endArtifactDraft, openArtifact, publishArtifactDraft } from "./hooks/use-artifacts";
export {
  openArtifactJob,
  refreshArtifactJobs,
  useJobsPaneListening,
} from "./hooks/use-artifact-jobs";
export { claimSharedArtifact, getArtifactJob, setArtifactBudget, stopArtifactJob } from "./lib/api";
export {
  ARTIFACT_BUDGET_EVENT,
  ARTIFACT_QUESTION_CLOSE_EVENT,
  ARTIFACT_QUESTION_EVENT,
  type ArtifactBudgetRequest,
  type ArtifactQuestion,
  detailRows,
} from "./lib/bridge-protocol";
export { isArtifactKind, type ArtifactKind } from "./lib/types";
