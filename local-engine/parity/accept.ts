/**
 * Puts T3's current shape of the named entries into the accepted list. It takes exact ids only: a person must
 * decide each one. A new entry needs `--feature`, `--internal` or `--replaced`.
 * Run: `node parity/accept.ts <id>... [--checkout <folder>] [--feature <id> [--adapter src/<file> [--through <text>]]] [--internal <reason>] [--replaced <decision>]`
 */
import { writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { parseArgs } from "node:util";
import { DECISIONS_FILE, needsDecision, readJson, SURFACE_FILE, type Decision, type Decisions } from "./check.ts";
import { PIN_DIR, readSurface, type Entry, type Surface } from "./surface.ts";

/** One entry on each line, sorted, so that a change is easy to review. */
export function write(file: string, data: Readonly<Record<string, Entry | Decision>>): void {
  const lines = Object.keys(data).sort().map((id) => `${JSON.stringify(id)}: ${JSON.stringify(data[id])}`);
  writeFileSync(file, `{\n${lines.join(",\n")}\n}\n`);
}

export function accept(
  ids: ReadonlyArray<string>,
  decision: Decision | undefined,
  lists: { readonly surface: Surface; readonly decisions: Decisions },
  current: Surface,
): { readonly surface: Surface; readonly decisions: Decisions } {
  const surface: Record<string, Entry> = { ...lists.surface };
  const decisions: Record<string, Decision> = { ...lists.decisions };
  for (const id of ids) {
    const entry = current[id];
    if (!entry) {
      if (!surface[id]) throw new Error(`There is no entry ${id}.`);
      delete surface[id];
      delete decisions[id];
      continue;
    }
    if (decision && needsDecision(id)) decisions[id] = decision;
    if (needsDecision(id) && !decisions[id]) throw new Error(`${id} is new: give --feature, --internal or --replaced.`);
    surface[id] = entry;
  }
  return { surface, decisions };
}

if (import.meta.main) {
  const text = { type: "string" } as const;
  const { values, positionals } = parseArgs({
    allowPositionals: true,
    options: { checkout: text, feature: text, adapter: text, through: text, internal: text, replaced: text },
  });
  const { feature, adapter, through, internal, replaced } = values;
  const given = [feature, internal, replaced].filter((value) => value !== undefined).length;
  if (positionals.length === 0 || given > 1 || (adapter && !feature) || (through && !adapter)) {
    throw new Error("Name at least one entry, and at most one of --feature, --internal and --replaced. --adapter goes with --feature, and --through with --adapter.");
  }
  const decision: Decision | undefined = feature ? { feature, ...(adapter ? { adapter } : {}), ...(through ? { through } : {}) } : internal ? { internal } : replaced ? { replaced } : undefined;
  const lists = { surface: readJson<Surface>(SURFACE_FILE), decisions: readJson<Decisions>(DECISIONS_FILE) };
  const next = accept(positionals, decision, lists, readSurface(resolve(values.checkout ?? PIN_DIR)));
  write(SURFACE_FILE, next.surface);
  write(DECISIONS_FILE, next.decisions);
  console.log(`Accepted ${positionals.length}. Now run: node parity/gaps.ts`);
}
