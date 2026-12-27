import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import path from "node:path";
import { RELEASES_URL, downloadUrl, fetchLatestRelease } from "./download-platforms.ts";

function releaseOf(...names: string[]) {
  return { version: "0.1.2", url: "", assets: names.map((name) => ({ name, url: `u/${name}` })) };
}

test("a download link finds its file in the release, also with the file names before 0.1.3", () => {
  const release = releaseOf(
    "Skynet-arm64.dmg.blockmap",
    "Skynet-arm64.dmg",
    "Skynet-0.1.2-win-x64.exe",
  );
  assert.equal(downloadUrl(release, "arm64.dmg"), "u/Skynet-arm64.dmg");
  assert.equal(downloadUrl(release, "x64.exe"), "u/Skynet-0.1.2-win-x64.exe");
});

test("a download link opens the releases page when the release or the file is missing", () => {
  assert.equal(downloadUrl(null, "x64.exe"), RELEASES_URL);
  assert.equal(downloadUrl(releaseOf("Skynet-arm64.dmg"), "x64.exe"), RELEASES_URL);
});

test("a failed GitHub answer gives no release", async (t) => {
  const signal = new AbortController().signal;
  t.mock.method(globalThis, "fetch", () => Promise.resolve(new Response("", { status: 403 })));
  assert.equal(await fetchLatestRelease(signal), null);
  t.mock.method(globalThis, "fetch", () => Promise.reject(new TypeError("offline")));
  assert.equal(await fetchLatestRelease(signal), null);
});

const catalog = (locale: string): Record<string, string> =>
  JSON.parse(
    fs.readFileSync(path.resolve(process.cwd(), `../i18n/locales/ui/${locale}.json`), "utf8"),
  );

test("regional copy follows existing spelling and terminology", () => {
  assert.match(catalog("en-GB")["downloads.web_description"] ?? "", /Optimise/);
  assert.match(catalog("pt-BR")["downloads.browser"] ?? "", /aplicativo/);
  assert.doesNotMatch(
    Object.entries(catalog("de"))
      .filter(([key]) => key.startsWith("downloads."))
      .map(([, value]) => value)
      .join(" "),
    /\b(du|dein\w*)\b/i,
  );
});

test("every localized Mac guide links to Downloads", () => {
  const docsRoot = path.resolve(process.cwd(), "src/features/docs/content");
  for (const locale of fs.readdirSync(docsRoot)) {
    if (!fs.statSync(path.join(docsRoot, locale)).isDirectory()) continue;
    const guide = fs.readFileSync(path.join(docsRoot, locale, "guides/mac-app.md"), "utf8");
    assert.ok(guide.includes("](/download)"), locale);
  }
});
