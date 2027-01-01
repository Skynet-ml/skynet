/** The list of everything that one T3 checkout offers. `read-surface.ts` fills it, `check.ts` compares it. */
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, realpathSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

export interface Entry {
  /** One line for each field or fact. A changed line is a changed shape. */
  readonly shape: ReadonlyArray<string>;
  /** T3's name for the entry in code, for example `serverGetConfig`. */
  readonly key?: string;
}
/** `<kind>:<name>` to entry. */
export type Surface = Readonly<Record<string, Entry>>;

export const ENGINE_DIR = fileURLToPath(new URL("../", import.meta.url));
const LINK_FILE = join(ENGINE_DIR, "node_modules/.t3-checkout");
if (!existsSync(LINK_FILE)) throw new Error("Run first: sh scripts/link-t3.sh <T3 checkout>");
/** The linked T3 checkout. The real path: `cpSync` refuses a source folder that is a symlink. */
export const PIN_DIR = realpathSync(readFileSync(LINK_FILE, "utf8").trim());

/** A child process reads the checkout: two T3 versions cannot be loaded in one process. */
export function readSurface(checkout: string): Surface {
  const output = execFileSync(process.execPath, [join(import.meta.dirname, "read-surface.ts"), realpathSync(checkout), PIN_DIR], {
    // Some T3 files use `createRequire`, which the resolver hook of `read-surface.ts` cannot serve.
    env: { ...process.env, NODE_PATH: join(PIN_DIR, "apps/server/node_modules") },
    maxBuffer: 256 * 1024 * 1024,
    stdio: ["ignore", "pipe", "inherit"],
  });
  return JSON.parse(output.toString("utf8")) as Surface;
}
