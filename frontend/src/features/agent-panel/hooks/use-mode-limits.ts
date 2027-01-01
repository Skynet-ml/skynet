"use client";

import * as React from "react";
import { engineCall } from "@/features/local-engine";
import type { ModeLimit } from "@/features/local-engine/types";
import { engineReady, PROVIDERS_CHANGED_EVENT } from "@/features/local-runtime";
import type { ChatMode } from "../lib/types";
import { PERMISSION_MODES } from "../lib/engine-turn-input";

export type ModeLimits = Partial<Record<ChatMode, ModeLimit["reason"]>>;

/**
 * The chat modes that do not run with this account in this folder, and why. Empty until the engine answers and
 * when it cannot, so a mode is marked only on a known reason. `check` asks again.
 */
export function useModeLimits(account: string | null, folder: string | null): { limits: ModeLimits; check: () => void } {
  const key = `${account}\n${folder}`;
  const [answer, setAnswer] = React.useState<{ key: string; limits: ModeLimits }>({ key, limits: {} });
  const last = React.useRef(0);
  const check = React.useCallback(async () => {
    const at = ++last.current;
    if (!account || !folder || !(await engineReady())) return;
    try {
      const found = await engineCall<readonly ModeLimit[]>("providers", "modeLimits", account, folder);
      if (at !== last.current) return;
      const reasons = new Map(found.map(({ mode, reason }) => [mode, reason]));
      const limits: ModeLimits = {};
      for (const mode of Object.keys(PERMISSION_MODES) as ChatMode[]) {
        const reason = reasons.get(PERMISSION_MODES[mode]);
        if (reason) limits[mode] = reason;
      }
      setAnswer({ key, limits });
    } catch {
      // The modes stay as they are; the next look asks again.
    }
  }, [account, folder, key]);
  React.useEffect(() => {
    const load = () => void check();
    load();
    window.addEventListener(PROVIDERS_CHANGED_EVENT, load);
    return () => {
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, load);
      last.current += 1;
    };
  }, [check]);
  return { limits: answer.key === key ? answer.limits : {}, check: () => void check() };
}
