// Make the web pages that T3's server sends: the page of a guest link, the page of a pair link, the sign-in page of the web screens, and one for each other address.
// They are Skynet's own pages. T3's web client is not in the bundle.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const source = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(source, "..", "..");
const readJson = (file) => JSON.parse(fs.readFileSync(path.join(repo, "i18n", file), "utf8"));

/** The texts of the pages, from the catalogs of the app. */
function guestTexts() {
  const { appName } = readJson("brand.json");
  return Object.fromEntries(["he", "en"].map((locale) => [locale, Object.fromEntries(
    Object.entries(readJson(`locales/ui/${locale}.json`))
      .filter(([key]) => key.startsWith("guest_page."))
      .map(([key, text]) => [key, text.replaceAll("{term.appName}", appName)]),
  )]));
}

/**
 * Build the pages into the folder that T3's server reads (`client` beside its `bin.mjs`).
 * The adapter has no esbuild of its own, so the caller gives one.
 * @param {{ build: (options: object) => Promise<{ metafile: { inputs: Record<string, unknown> } }> }} esbuild
 * @param {string} out
 * @returns {Promise<string[]>} The files that went in, for the licence list.
 */
export async function buildGuestPages(esbuild, out) {
  const { metafile } = await esbuild.build({
    entryPoints: { "skynet-guest": path.join(source, "guest.ts"), "skynet-pair": path.join(source, "pair.ts"), "skynet-browser": path.join(source, "browser.ts"), "skynet-home": path.join(source, "home.ts") },
    outdir: out,
    absWorkingDir: source,
    bundle: true,
    minify: true,
    platform: "browser",
    format: "esm",
    target: "es2022",
    metafile: true,
    logLevel: "warning",
  });
  // "<" could close the script element that holds the texts.
  const texts = JSON.stringify(guestTexts()).replaceAll("<", "\\u003c");
  const template = fs.readFileSync(path.join(source, "page.html"), "utf8");
  for (const [folder, script] of [["", "skynet-home"], ["guest", "skynet-guest"], ["pair", "skynet-pair"], ["browser", "skynet-browser"]]) {
    fs.mkdirSync(path.join(out, folder), { recursive: true });
    fs.writeFileSync(path.join(out, folder, "index.html"), template.replace("{{script}}", () => script).replace("{{texts}}", () => texts));
  }
  fs.copyFileSync(path.join(source, "page.css"), path.join(out, "skynet.css"));
  fs.copyFileSync(path.join(repo, "frontend", "public", "favicon.png"), path.join(out, "skynet.png"));
  return Object.keys(metafile.inputs).map((file) => path.resolve(source, file));
}
