/**
 * Check the built HTML: each page must load its message catalog after the
 * visible text and before Next's start script and page data.
 *
 * React reads the catalog when it hydrates, and the parser reaches the start
 * script only after the catalog tags. Next writes that script, not this repo, so
 * a Next upgrade can move it. A page would then show raw keys, but only when the
 * catalog arrives late.
 *
 * Needs a finished `npm run build`. The CI build check runs it. Exits 1 and
 * lists the pages with a wrong order.
 */

import { spawn } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { encode } from "next-auth/jwt";

const PORT = process.env.PORT ?? "3999";
const ORIGIN = `http://127.0.0.1:${PORT}`;
const AUTH_SECRET = "check-only";
const PAGES = ["/login", "/", "/docs", "/docs/he", "/blog", "/terms", "/download"];
const SIGNED_IN_PAGES = [
  "/",
  "/chat",
  "/submit",
  "/datasets",
  "/explore",
  "/storage",
  "/optimizations/none",
  "/share/none",
  "/chat/share/none",
  "/no-such-page",
];

/** List what is wrong with the catalog tags of one page. */
function problems(html) {
  const tags = html.match(/<script id="app-messages"[^>]*>/g) ?? [];
  if (tags.length !== 1) return [`${tags.length} catalog scripts`];
  const catalog = html.indexOf(tags[0]);
  const retry = html.indexOf("<script>window.__APP_MESSAGES__||");
  // Turbopack puts the id on an inline start script, webpack on one with a src.
  const start = html.search(/<script (?:src="[^"]*" )?id="_R_"/);
  const data = html.indexOf("self.__next_f");
  const found = [];
  if (/ (async|defer)\b/.test(tags[0])) found.push("the catalog script does not stop the parser");
  if (catalog < html.indexOf("<body")) found.push("the catalog script is in the head");
  if (retry < catalog) found.push("the retry script is not after the catalog script");
  if (start < 0 || data < 0) found.push("no start script or no page data");
  if (retry > start) found.push("the start script comes before the catalog");
  if (retry > data) found.push("the page data comes before the catalog");
  return found;
}

const root = join(dirname(fileURLToPath(import.meta.url)), "..", ".next", "standalone");
const server = spawn(process.execPath, ["server.js"], {
  cwd: root,
  env: {
    ...process.env,
    PORT,
    HOSTNAME: "127.0.0.1",
    AUTH_SECRET,
    AUTH_TRUST_HOST: "true",
    // No backend: the check reads only the server HTML.
    API_URL: "http://127.0.0.1:9",
  },
  stdio: ["ignore", "ignore", "inherit"],
});
let failed = 0;
try {
  for (let i = 0; ; i++) {
    if (await fetch(`${ORIGIN}/login`).then((r) => r.ok, () => false)) break;
    if (i === 120 || server.exitCode !== null) throw new Error("the server did not start");
    await new Promise((done) => setTimeout(done, 500));
  }
  const session = await encode({
    secret: AUTH_SECRET,
    salt: "authjs.session-token",
    token: { name: "Check", email: "check@example.test", role: "user" },
  });
  for (const [pages, cookie] of [
    [PAGES, ""],
    [SIGNED_IN_PAGES, `authjs.session-token=${session}`],
  ]) {
    for (const page of pages) {
      const response = await fetch(ORIGIN + page, { headers: { cookie }, redirect: "manual" });
      const found =
        response.status === 200 || response.status === 404
          ? problems(await response.text())
          : [`status ${response.status}`];
      if (found.length > 0) failed++;
      const who = cookie ? "signed in" : "signed out";
      if (found.length > 0) console.error(`error: catalog-order: ${page} (${who}): ${found.join("; ")}`);
    }
  }
} finally {
  server.kill();
}
if (failed > 0) process.exit(1);
console.log(`catalog order check: ${PAGES.length + SIGNED_IN_PAGES.length} pages, 0 offenders`);
