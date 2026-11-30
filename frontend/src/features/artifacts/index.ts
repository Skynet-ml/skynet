/** Artifacts (SKY-1048): the right pane's tabs, the viewer and the chat's open channel. */

export { ArtifactDialog, PaneHost } from "./components/PaneHost";
export { cardKey } from "./components/VersionSwitcher";
export { kindLabel } from "./components/ArtifactHeader";
export {
  endArtifactDraft,
  openArtifact,
  publishArtifactDraft,
  type ArtifactDraft,
  type ArtifactOpen,
  type PaneTab,
} from "./hooks/use-artifacts";
export { useArtifactsEnabled } from "./hooks/use-artifacts-enabled";
export { isArtifactKind, type Artifact, type ArtifactKind, type ArtifactVersion } from "./lib/types";
