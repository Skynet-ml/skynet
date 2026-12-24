/*
 * GET /oauth/client.json returns the Skynet OAuth client document for the
 * deployment's site and API URLs. The cases import `@/` paths, which node
 * --test cannot load. Under `npm run test:unit` this file only spawns itself
 * in a jiti child, where the cases below run.
 */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

const self = fileURLToPath(import.meta.url);
const frontend = path.resolve(path.dirname(self), "../../../..");

if (!process.env.JITI_ALIAS) {
  void it("oauth client document route tests pass under jiti", () => {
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
  const { GET } = await import("@/app/oauth/client.json/route");
  const { GET: getWeb } = await import("@/app/oauth/web/client.json/route");

  const deployments = [
    {
      name: "staging",
      site: "https://staging.skynetml.com",
      api: "https://api-staging.skynetml.com",
    },
    { name: "production", site: "https://skynetml.com", api: "https://api.skynetml.com" },
  ];

  void describe("GET /oauth/client.json", () => {
    for (const { name, site, api } of deployments) {
      void it(`describes the ${name} client`, async () => {
        process.env.NEXT_PUBLIC_SITE_URL = site;
        // A trailing slash on the API URL must not double the callback slash.
        process.env.API_URL = `${api}/`;
        const response = GET();
        assert.equal(response.status, 200);
        assert.match(response.headers.get("Content-Type") ?? "", /^application\/json/);
        assert.equal(response.headers.get("Cache-Control"), "public, max-age=3600");
        assert.deepEqual(await response.json(), {
          client_id: `${site}/oauth/client.json`,
          client_name: "Skynet",
          client_uri: site,
          // The Mac app's loopback listener picks a free port at sign-in;
          // RFC 8252 lets a loopback redirect use any port.
          redirect_uris: [`${api}/mcp/connections/callback`, "http://127.0.0.1/callback"],
          grant_types: ["authorization_code", "refresh_token"],
          response_types: ["code"],
          token_endpoint_auth_method: "none",
        });
      });
      void it(`lists only the hosted callback in the ${name} web client`, async () => {
        process.env.NEXT_PUBLIC_SITE_URL = site;
        process.env.API_URL = `${api}/`;
        const document = await getWeb().json();
        assert.equal(document.client_id, `${site}/oauth/web/client.json`);
        assert.deepEqual(document.redirect_uris, [`${api}/mcp/connections/callback`]);
      });
    }
  });
}
