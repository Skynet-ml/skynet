import type * as React from "react";

import { Folder, FolderDashed, GithubLogo, GitlabLogo } from "@/shared/ui/icons";

import type { WorkspaceProvider } from "./chat-workspace";

type WorkspaceIcon = React.ComponentType<{ className?: string }>;

/** The icon of a chat's project, by where it lives; the chip and the sidebar groups share it. */
export const WORKSPACE_ICONS: Record<WorkspaceProvider, WorkspaceIcon> = {
  github: GithubLogo,
  gitlab: GitlabLogo,
  local: Folder,
};

/** The icon of the optimizations with no project; a chat with none shows its place. */
export const NO_WORKSPACE_ICON: WorkspaceIcon = FolderDashed;
