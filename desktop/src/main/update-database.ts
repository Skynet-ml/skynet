import fs from "node:fs";
import path from "node:path";
import { channelOf, type SwitchBlock } from "./update-state";

/** The database changes of the build that runs (scripts/release-database.mjs). `engine` is the number of the chat engine. */
export type OwnDatabase = { engine: number | null; heads: string[] };

/** The database changes of this build, or null when the build does not say. */
export function readOwnDatabase(resourcesDir: string): OwnDatabase | null {
  try {
    const { engine, heads } = JSON.parse(fs.readFileSync(path.join(resourcesDir, "database.json"), "utf8")) as Partial<OwnDatabase>;
    if (!Array.isArray(heads) || heads.length === 0) return null;
    return { engine: typeof engine === "number" ? engine : null, heads };
  } catch {
    return null;
  }
}

/**
 * T3's check before a change of the update channel (`channelSwitchBlock`), also
 * for Skynet's own database. Null means that the offered build can open the
 * databases of this one. A newer build of the same channel always can.
 */
export function switchBlock(running: string, own: OwnDatabase | null, offer: { name: string; database?: unknown }): SwitchBlock | null {
  if (channelOf(running) === channelOf(offer.name)) return null;
  const known = offer.database as { engine?: unknown; revisions?: unknown } | null | undefined;
  const block = (reason: SwitchBlock["reason"]): SwitchBlock => ({ version: offer.name, reason });
  if (!own || !known || !Array.isArray(known.revisions)) return block("unknown");
  const revisions = new Set<unknown>(known.revisions);
  if (!own.heads.every((head) => revisions.has(head))) return block("database");
  if (own.engine === null) return null;
  return typeof known.engine === "number" && known.engine >= own.engine ? null : block("database");
}
