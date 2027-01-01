"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { keepEngineWatch } from "@/features/local-engine";
import type { AgentTheme } from "@/features/local-engine/types";
import { useEngineReady } from "@/features/local-runtime";
import { ApiError, deleteAppTheme, saveAppTheme } from "@/shared/lib/api";
import { parseCustomTheme } from "@/shared/lib/custom-theme";
import { setDevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import { useColorTheme } from "@/shared/providers";

import { chatRowLayoutOf } from "./lib/row-layout";
import { showThemeBackground } from "./lib/theme-background";
import { showThemeCss } from "./lib/theme-css";

const COLORS_KEY = "app.agent-theme.colors";
const MODE_KEY = "app.agent-theme.mode";
const ROWS_KEY = "app.agent-theme.rows";

function applied(key: string): string {
  try {
    return window.localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

function record(key: string, setAt: string): void {
  try {
    window.localStorage.setItem(key, setAt);
  } catch {
    // Storage is blocked: the same look applies again after a reload.
  }
}

/**
 * Applies the look that an agent set with its theme tool. Each set applies once, so what the user
 * chooses later stays. The colors are the account's custom colors: Settings shows and removes them.
 * The theme's style sheet and picture show only while its colors are the account's colors.
 */
export function useAgentTheme(): void {
  const ready = useEngineReady();
  const { customTheme, setCustomTheme, setTheme } = useColorTheme();
  const [look, setLook] = React.useState<AgentTheme | null>(null);
  const latest = React.useRef({ setCustomTheme, setTheme });
  React.useEffect(() => {
    latest.current = { setCustomTheme, setTheme };
  });

  React.useEffect(() => {
    if (!ready) return;
    let alive = true;
    // One look at a time: a slow save must not land after a newer one.
    let queue: Promise<void> = Promise.resolve();

    const applyColors = async (look: AgentTheme) => {
      // A theme without its file yet comes again when the file is there.
      if (!look.setAt || look.missing || applied(COLORS_KEY) === look.setAt) return;
      try {
        if (look.colors) {
          const { label, light, dark } = look.colors;
          const only = light && dark ? null : light ? "light" : "dark";
          const saved = await saveAppTheme({ label, only, contrast: "normal", light, dark });
          if (alive) latest.current.setCustomTheme(parseCustomTheme(saved.custom_theme));
        } else {
          await deleteAppTheme();
          if (alive) latest.current.setCustomTheme(null);
        }
      } catch (error) {
        // Unreadable colors stay unreadable. Another failure tries again with the next look.
        if (!(error instanceof ApiError) || error.status !== 422) return;
        if (alive) toast.error(msg("agent_theme.refused"));
      }
      record(COLORS_KEY, look.setAt);
    };

    const stop = keepEngineWatch<AgentTheme>(
      "agentTheme",
      "watch",
      [],
      (look) => {
        if (look.appearance && look.appearanceSetAt && applied(MODE_KEY) !== look.appearanceSetAt) {
          latest.current.setTheme(look.appearance);
          record(MODE_KEY, look.appearanceSetAt);
        }
        if (look.rowLayoutSetAt && applied(ROWS_KEY) !== look.rowLayoutSetAt) {
          setDevicePrefs({ chatRowLayout: chatRowLayoutOf(look.rowLayout) });
          record(ROWS_KEY, look.rowLayoutSetAt);
        }
        queue = queue.then(async () => {
          if (alive) await applyColors(look);
          if (alive) setLook(look);
        });
      },
      // The colors on the screen stay as they are.
      () => undefined,
    );
    return () => {
      alive = false;
      stop();
    };
  }, [ready]);

  const active =
    !!look?.colors &&
    customTheme?.label === look.colors.label &&
    applied(COLORS_KEY) === look.setAt;
  const css = active ? look.css : "";
  const themeId = active ? look.id : "";
  const picture = active ? look.background : "";
  React.useEffect(() => {
    if (!css) return;
    showThemeCss(css);
    return () => showThemeCss("");
  }, [css]);
  // `picture` changes with the file, so a new picture of the same theme loads again.
  React.useEffect(() => (picture ? showThemeBackground(themeId) : undefined), [themeId, picture]);
}
