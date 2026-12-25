import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const srcUrl = new URL("../../../", import.meta.url);

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/"))
      return { shortCircuit: true, url: new URL(`${specifier.slice(2)}.ts`, srcUrl).href };
    if (specifier.startsWith(".") && !/\.[cm]?[jt]sx?$/.test(specifier) && context.parentURL)
      return { shortCircuit: true, url: new URL(`${specifier}.ts`, context.parentURL).href };
    return nextResolve(specifier, context);
  },
});

const { OPTIMIZER_SOURCES, optimizerSources } = await import("./optimizer-sources.ts");

const ARXIV_ABS = /^https:\/\/arxiv\.org\/abs\/\d{4}\.\d{4,5}$/;
const GITHUB_REPO = /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+$/;

void test("every paper is an arXiv abstract page and every repo a GitHub repo root", () => {
  for (const [id, sources] of Object.entries(OPTIMIZER_SOURCES)) {
    assert.ok(sources && sources.length > 0, `${id} has an empty source list`);
    for (const source of sources) {
      assert.ok(source.title.trim(), `${id} has a source without a title`);
      assert.match(source.url, source.kind === "paper" ? ARXIV_ABS : GITHUB_REPO, `${id}: ${source.url}`);
    }
  }
});

void test("choices without a primary source get no link", () => {
  assert.deepEqual(optimizerSources("auto"), []);
  assert.deepEqual(optimizerSources("best_of_n"), []);
});
