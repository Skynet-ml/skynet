import { EngineError } from "@/features/local-engine";

/** The engine tells no time for its start, so a read asks again after this. */
export const START_WAIT_MS = 2_000;

export const engineStarts = (error: unknown) =>
  error instanceof EngineError && error.reason === "starting";

export const engineIsOff = (error: unknown) =>
  error instanceof EngineError && (error.reason === "off" || error.code === "unsupported");
