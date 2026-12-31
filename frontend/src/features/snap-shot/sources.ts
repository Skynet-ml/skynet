/** What the user captured, by the name of the picture. The composer, the kept draft and the message read it. */
import type { SnapShotSource } from "@/features/local-engine/types";

const sources = new Map<string, SnapShotSource>();

/** Remember the window of a picture. The name of a capture holds its time, so no two are equal. */
export function rememberSource(name: string, source: SnapShotSource): void {
  sources.set(name, source);
}

/** The window of a picture; undefined for a picture that is not a capture of a window. */
export const sourceOf = (name: string | undefined): SnapShotSource | undefined =>
  name === undefined ? undefined : sources.get(name);
