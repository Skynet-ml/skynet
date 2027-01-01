import { useEngineState } from "@/features/local-runtime";

/** True in the Mac app's local mode while the engine is on, also while it starts. False until that is known. */
export function useEngineOn(): boolean {
  const state = useEngineState();
  return state !== null && state !== "off";
}
