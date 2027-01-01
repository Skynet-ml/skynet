"use client";

import * as React from "react";

import { useSettingsActions } from "./use-settings-modal";

/** The settings focus that opens the "Use in another app" dialog on the API & MCP tab. */
export const MCP_SETUP_FOCUS = "use-in-another-app";

/** Open Settings > API & MCP with the "Use in another app" dialog on top. */
export function useOpenMcpSetup(): () => void {
  const { openTo } = useSettingsActions();
  return React.useCallback(() => openTo("api", MCP_SETUP_FOCUS), [openTo]);
}
