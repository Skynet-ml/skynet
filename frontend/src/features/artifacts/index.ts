/** Artifacts (SKY-1048): the right pane's tabs, the viewer and the chat's open channel. */

export { PaneHost, type FilePickerProps } from "./components/PaneHost";
export { ProjectActionsMenu } from "./components/ProjectActionsMenu";
export { ArtifactDialog } from "./tabs/artifact-tab";
export { ChatSetupContext } from "./tabs/setup-tab";
export { clickDatasetLink, datasetHref, openDatasetTab } from "./tabs/data-tab";
export { libraryHref } from "./tabs/library-tab";
export { runInTerminal, setTerminalAccounts } from "./tabs/terminal-tab";
export { newPaneChat } from "./tabs/terminal-tabs";
export {
  openPaneTab,
  PANE_TAB_OPEN_EVENT,
  paneTabAction,
  parsePaneTabs,
  requestSetupLaunch,
  type PaneTabs,
  type PaneTabsSnapshot,
} from "./tabs/registry";
export { cardKey } from "./components/VersionSwitcher";
export { titleDir } from "./components/ArtifactHeader";
export { FloatingBrowser } from "./components/FloatingBrowser";
export { EngineVisual } from "./components/EngineVisual";
export { usePictureTheme } from "./hooks/use-picture-theme";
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
export { useBrowserPicks } from "./lib/browser-picks";
export { isArtifactKind, type ArtifactKind } from "./lib/types";
