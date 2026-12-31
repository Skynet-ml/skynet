"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineWatch } from "@/features/local-engine";
import type { AgentTheme } from "@/features/local-engine/types";
import { useEngineReady } from "@/features/local-runtime";
import { ApiError, deleteAppTheme, saveAppTheme } from "@/shared/lib/api";
import { parseCustomTheme } from "@/shared/lib/custom-theme";
import { msg } from "@/shared/lib/messages";
import { useColorTheme } from "@/shared/providers";

const COLORS_KEY = "app.agent-theme.colors";
const MODE_KEY = "app.agent-theme.mode";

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
 */
export function useAgentTheme(): void {
  const ready = useEngineReady();
  const { setCustomTheme, setTheme } = useColorTheme();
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

    const stop = engineWatch<AgentTheme>(
      "agentTheme",
      "watch",
      [],
      (look) => {
        if (look.appearance && look.appearanceSetAt && applied(MODE_KEY) !== look.appearanceSetAt) {
          latest.current.setTheme(look.appearance);
          record(MODE_KEY, look.appearanceSetAt);
        }
        queue = queue.then(() => (alive ? applyColors(look) : undefined));
      },
      // The colors on the screen stay as they are.
      () => undefined,
    );
    return () => {
      alive = false;
      stop();
    };
  }, [ready]);
}
