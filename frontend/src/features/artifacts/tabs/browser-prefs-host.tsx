"use client";

import * as React from "react";

import { useEngineOn } from "@/features/devices";
import { engineCall } from "@/features/local-engine";
import {
  BROWSER_VIEWPORTS,
  DEFAULT_PROFILE,
  INCOGNITO_PROFILE,
  useBrowserPrefs,
} from "@/shared/lib/browser-prefs";
import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { pageKeys, useKeyRules } from "@/shared/lib/key-rules";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";

import { browserBridge } from "./browser-state";
import { useBrowserTexts } from "./browser-texts";

/**
 * Sends the browser settings of this window to the desktop app and to the engine, at the start and
 * after each change. Neither of them can read the settings, and an agent's tab must follow them too.
 */
export function BrowserPrefsHost() {
  const engineOn = useEngineOn();
  // Also without a chat on screen: a page can meet a bad certificate at any time.
  useBrowserTexts(isLocalMode() ? browserBridge() : null);
  const { profiles, defaultProfile, zoom, appearance, viewport, recordingRate } = useBrowserPrefs();
  const { linkTarget } = useDevicePrefs();
  React.useEffect(() => {
    if (!isLocalMode()) return;
    void browserBridge()
      ?.setDefaults?.({
        profile: defaultProfile,
        zoom,
        colorScheme: appearance,
        viewport: BROWSER_VIEWPORTS[viewport],
      })
      .catch(() => undefined);
  }, [defaultProfile, zoom, appearance, viewport]);
  const rules = useKeyRules();
  React.useEffect(() => {
    if (!isLocalMode()) return;
    void browserBridge()?.setKeys?.(rules && pageKeys(rules)).catch(() => undefined);
  }, [rules]);
  React.useEffect(() => {
    if (!engineOn || !browserBridge()) return;
    // The engine keeps its last settings when this fails, and the next start sends them again.
    void engineCall("browser", "report", {
      profiles: [
        { id: DEFAULT_PROFILE, name: msg("agent.browser.profile_default"), kind: "persistent" },
        ...profiles.map(({ id, name }) => ({ id, name, kind: "persistent" })),
        { id: INCOGNITO_PROFILE, name: msg("agent.browser.profile_incognito"), kind: "incognito" },
      ],
      defaultProfileId: defaultProfile,
      recordingFrameRate: recordingRate,
      linkTarget,
    }).catch(() => undefined);
  }, [engineOn, profiles, defaultProfile, recordingRate, linkTarget]);
  return null;
}
