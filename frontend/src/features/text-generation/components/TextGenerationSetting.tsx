"use client";

import { useTextGeneration } from "../hooks/use-text-generation";
import { TextGenerationRow } from "./TextGenerationRow";

/** The row with the engine's own choice. There is no row while the engine is off. */
export function TextGenerationSetting() {
  const row = useTextGeneration();
  return row && <TextGenerationRow {...row} />;
}
