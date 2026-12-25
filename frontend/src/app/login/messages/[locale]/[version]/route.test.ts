/*
 * GET /login/messages/<locale>/<version> serves the page catalog as a script.
 * The cases import `@/` paths, which node --test cannot load. Under
 * `npm run test:unit` this file only spawns itself in a jiti child, where the
 * cases below run.
 */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const self = fileURLToPath(import.meta.url);
const frontend = path.resolve(path.dirname(self), "../../../../../..");

if (!process.env.JITI_ALIAS) {
  void it("messages route tests pass under jiti", () => {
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
  const { GET } = await import("@/app/login/messages/[locale]/[version]/route");
  const { messagesRetryScript, messagesScript } = await import(
    "@/shared/lib/messages-script.server"
  );
  const { default: robots } = await import("@/app/robots");
  const { LOCALE_REGISTRY } = await import("@/shared/lib/locale");
  const { buildActiveCatalog } = await import("@/shared/lib/messages.server");
  const { proxyRoute } = await import("@/shared/lib/proxy-route");
  const { browserCatalog } = await import("@/shared/lib/runtime-messages");

  /** Call the route the way the page's script tag does. */
  function get(locale: string, version: string) {
    return GET(new Request("https://example.test/"), {
      params: Promise.resolve({ locale, version }),
    });
  }

  void describe("GET /login/messages", () => {
    for (const locale of Object.keys(LOCALE_REGISTRY) as Array<keyof typeof LOCALE_REGISTRY>) {
      void it(`sets the whole ${locale} page catalog and stays in the cache`, async () => {
        const { version } = messagesScript(locale);
        const response = await get(locale, version);
        assert.match(response.headers.get("Cache-Control")!, /immutable/);
        const window: { __APP_MESSAGES__?: Record<string, string> } = {};
        vm.runInNewContext(await response.text(), { window });
        assert.deepEqual(
          { ...window.__APP_MESSAGES__ },
          browserCatalog(buildActiveCatalog(locale)),
        );
      });
    }

    void it("does not let the browser keep an answer for another release's URL", async () => {
      const response = await get("en", "0000000000000000");
      assert.equal(response.status, 200);
      assert.equal(response.headers.get("Cache-Control"), "no-store");
      assert.equal(await response.text(), messagesScript("en").body);
    });

    void it("refuses an unknown locale", async () => {
      assert.equal((await get("__proto__", "x")).status, 404);
    });

    void it("is open to a signed-out page", () => {
      assert.equal(proxyRoute("app.example", messagesScript("en").src, {}), "pass");
    });

    void it("is open to a crawler, although /login is not", () => {
      const rules = robots().rules as { allow: string[]; disallow: string[] };
      const { src } = messagesScript("en");
      const longest = (paths: string[]) =>
        Math.max(0, ...paths.filter((p) => src.startsWith(p)).map((p) => p.length));
      // A crawler obeys the longest rule that matches the path.
      assert.ok(longest(rules.allow) > longest(rules.disallow));
      assert.ok(longest(rules.disallow) > 0);
    });
  });

  void describe("messagesRetryScript", () => {
    /** Run the retry script in a page with this catalog; return what it writes. */
    function written(catalog: unknown) {
      const out: string[] = [];
      vm.runInNewContext(messagesRetryScript("/m"), {
        window: { __APP_MESSAGES__: catalog },
        document: { write: (html: string) => out.push(html) },
      });
      return out;
    }

    void it("loads the script again only when the first request failed", () => {
      assert.deepEqual(written({ a: "A" }), []);
      assert.deepEqual(written(undefined), ['<script src="/m?retry"></script>']);
    });
  });
}
