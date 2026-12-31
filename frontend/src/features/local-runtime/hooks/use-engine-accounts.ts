"use client";

import * as React from "react";
import { PROVIDERS_CHANGED_EVENT } from "../lib/add-provider";
import { type EngineAccountInfo, engineAccounts, saveAccountColor } from "../lib/engine-accounts";

/** The engine's rows of the accounts, and a change of an account's color. Empty until the engine answers. */
export function useEngineAccounts(key: string) {
  const [rows, setRows] = React.useState<readonly EngineAccountInfo[]>([]);
  // A list that began before a pick, or before a newer list, is old.
  const version = React.useRef(0);
  const load = React.useCallback(async () => {
    const at = ++version.current;
    const next = await engineAccounts();
    if (next && at === version.current) setRows(next);
  }, []);
  React.useEffect(() => {
    void load();
    const reload = () => void load();
    window.addEventListener(PROVIDERS_CHANGED_EVENT, reload);
    return () => {
      version.current += 1;
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, reload);
    };
  }, [load, key]);

  // The color picker gives each color on the way. One save runs at a time, and then only the last color.
  const waiting = React.useRef(new Map<string, string | null>());
  const saving = React.useRef<Promise<boolean> | null>(null);
  const saveAll = async () => {
    let saved = true;
    while (waiting.current.size) {
      const [account, color] = [...waiting.current][0]!;
      waiting.current.delete(account);
      saved = (await saveAccountColor(account, color)) && saved;
    }
    saving.current = null;
    if (!saved) await load();
    return saved;
  };
  /** Whether it saved. After a failure, the rows show what the engine has. */
  const setColor = (account: string, color: string | null): Promise<boolean> => {
    version.current += 1;
    setRows((now) => now.map((row) => (row.account === account ? { ...row, color } : row)));
    waiting.current.set(account, color);
    // A pick during a save goes with it, and that save tells of a failure.
    if (saving.current) return Promise.resolve(true);
    saving.current = saveAll();
    return saving.current;
  };
  return { rows, setColor };
}
