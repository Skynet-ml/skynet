import * as React from "react";

import { engineCall, EngineError, engineStatus, useEngineRead } from "@/features/local-engine";

const readOff = () => engineCall<string[]>("skills", "disabled");
const key = (name: string) => name.toLowerCase();

/**
 * The switch that turns a skill off for every agent without a change to its file.
 *
 * Only the chat engine has it. While the engine is off, `set` gives false, and the caller changes the file.
 */
export function useSkillSwitch() {
  const { shown, data, failed, refreshing, reload } = useEngineRead(readOff);
  // What the user chose while the engine answers.
  const [chosen, setChosen] = React.useState<ReadonlyMap<string, boolean>>(new Map());
  const off = React.useMemo(() => new Set((data ?? []).map(key)), [data]);

  const choose = (name: string, enabled: boolean | null) =>
    setChosen((old) => {
      const next = new Map(old);
      if (enabled === null) next.delete(key(name));
      else next.set(key(name), enabled);
      return next;
    });

  return {
    /** The engine keeps the switch, but its list is not here yet. */
    waits: shown && data === null,
    failed: shown && failed && data === null,
    refreshing,
    reload,
    /** Whether the engine keeps the switch now. */
    byName: shown,
    isOff: (name: string) => {
      const enabled = chosen.get(key(name));
      return enabled === undefined ? off.has(key(name)) : !enabled;
    },
    /** Switch a skill by its name. False means that there is no engine to do it. */
    async set(name: string, enabled: boolean): Promise<boolean> {
      if ((await engineStatus()).state === "off") return false;
      choose(name, enabled);
      try {
        await engineCall<string[]>("skills", "setEnabled", name, enabled);
        await reload(true);
        return true;
      } catch (error) {
        if (error instanceof EngineError && error.code === "unsupported") return false;
        throw error;
      } finally {
        choose(name, null);
      }
    },
  };
}
