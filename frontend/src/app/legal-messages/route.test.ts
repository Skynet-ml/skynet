/*
 * GET /legal-messages returns only the server-only legal keys
 * (`SERVER_ONLY_KEY_PREFIXES`) for a known locale, else for the default
 * locale. The cases import `@/` paths, which node --test cannot load. Under
 * `npm run test:unit` this file only spawns itself in a jiti child, where the
 * cases below run.
 */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

const self = fileURLToPath(import.meta.url);
const frontend = path.resolve(path.dirname(self), "../../..");

if (!process.env.JITI_ALIAS) {
  void it("legal-messages route tests pass under jiti", () => {
    // Without NODE_TEST_CONTEXT the child prints its own TAP report, so the
    // `# fail 0` check below can read it.
    const { NODE_TEST_CONTEXT: _parent, ...env } = process.env;
    const result = spawnSync(path.join(frontend, "node_modules/.bin/jiti"), [self], {
      cwd: frontend,
      encoding: "utf8",
      env: {
        ...env,
        JITI_ALIAS: JSON.stringify({ "@/": `${path.join(frontend, "src")}/` }),
      },
    });
    assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`);
    assert.match(result.stdout, /# fail 0/);
  });
} else {
  const { GET } = await import("@/app/legal-messages/route");
  const { DEFAULT_LOCALE } = await import("@/shared/lib/locale");
  const { buildActiveCatalog } = await import("@/shared/lib/messages.server");

  const LEGAL = /^legal\.(terms|privacy|chrome)\./;

  /** Call the route with `query` and return the response and its JSON body. */
  async function get(query: string) {
    const response = GET(new Request(`https://example.test/legal-messages${query}`));
    return { response, body: (await response.json()) as Record<string, string> };
  }

  /** Return the catalog entries for `locale` that the route must return. */
  function expected(locale: "en" | "he") {
    return Object.fromEntries(
      Object.entries(buildActiveCatalog(locale)).filter(([key]) => LEGAL.test(key)),
    );
  }

  void describe("GET /legal-messages", () => {
    void it("returns only the legal terms, privacy and chrome keys of the asked locale", async () => {
      const { response, body } = await get("?locale=he");
      assert.equal(response.status, 200);
      assert.equal(response.headers.get("Cache-Control"), "private, max-age=300");
      const keys = Object.keys(body);
      assert.ok(keys.some((key) => key.startsWith("legal.terms.")));
      assert.ok(keys.some((key) => key.startsWith("legal.privacy.")));
      assert.ok(keys.some((key) => key.startsWith("legal.chrome.")));
      assert.deepEqual(keys.filter((key) => !LEGAL.test(key)), []);
      // The link labels stay in the page catalog, not in this answer.
      assert.equal(body["legal.terms_link"], undefined);
      assert.deepEqual(body, expected("he"));
      assert.notDeepEqual(body, expected("en"));
    });

    for (const query of ["?locale=__proto__", ""]) {
      void it(`falls back to the default locale for "${query}"`, async () => {
        const { response, body } = await get(query);
        assert.equal(response.status, 200);
        assert.equal(response.headers.get("Cache-Control"), "private, max-age=300");
        assert.equal(DEFAULT_LOCALE, "en");
        assert.deepEqual(body, expected("en"));
      });
    }
  });
}
