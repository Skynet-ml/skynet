import path from "node:path";
import { DROP_NODE_MODE, installLauncher } from "./pi";

/** The CLI entry of the package that scripts/bundle-resources.mjs stages into stage/sandbox-runtime. */
const SANDBOX_CLI = path.join("sandbox-runtime", "node_modules", "@anthropic-ai", "sandbox-runtime", "dist", "cli.js");

// The runtime reads its arguments with commander. In an Electron binary, commander takes the CLI's own
// path as the first argument unless defaultApp is set, so the runtime would ignore --settings.
const PRELUDE = `${DROP_NODE_MODE};process.defaultApp=true`;

/**
 * Write `<binDir>/sandbox-runtime` for the bundled OS sandbox and return its
 * path, or delete an old one and return null when the app has no bundle. The
 * backend then refuses sandboxed commands; it never runs them unprotected.
 */
export function installSandboxLauncher(resourcesDir: string, binDir: string, node: string): string | null {
  return installLauncher(path.join(binDir, "sandbox-runtime"), node, path.join(resourcesDir, SANDBOX_CLI), PRELUDE);
}
