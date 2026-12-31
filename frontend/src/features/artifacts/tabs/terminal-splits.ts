/*
 * The shells that one Terminal tab shows side by side or one above the other. The tab's own shell
 * is the first; the tab's `ref` holds the others, for example `h:99,98`. A capital letter,
 * `H:99,98`, says that the user closed the tab's own shell and the others stay.
 */

/** As in the engine's own terminal: four in one tab. */
export const MAX_PANES = 4;

/** `h` puts the shells side by side, `v` one above the other. */
export type SplitDirection = "h" | "v";

export interface Splits {
  direction: SplitDirection;
  /** The shell numbers after the tab's own shell. */
  shells: readonly number[];
  /** The tab's own shell shows. False only while another shell shows. */
  own: boolean;
}

/** Read a tab's `ref`. A missing or broken value is one shell alone. */
export function parseSplits(ref: string | null): Splits {
  const found = /^([hv]):(\d{1,2}(?:,\d{1,2})*)$/i.exec(ref ?? "");
  const listed = [...new Set((found?.[2] ?? "").split(",").map(Number))].filter((n) => n > 0);
  const shells = listed.slice(0, MAX_PANES - 1);
  if (!found || shells.length === 0) return { direction: "h", shells: [], own: true };
  const direction = found[1]!.toLowerCase() as SplitDirection;
  return { direction, shells, own: found[1] === direction };
}

export const formatSplits = ({ direction, shells, own }: Splits): string | null =>
  shells.length > 0 ? `${own ? direction : direction.toUpperCase()}:${shells.join(",")}` : null;
