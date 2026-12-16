/*
 * GET /oauth/<callbackId>/client.json returns the Mac app's per-server OAuth
 * client document. The cases import `@/` paths, which node --test cannot
 * load. Under `npm run test:unit` this file only spawns itself in a jiti
 * child, where the cases below run.
 */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

const self = fileURLToPath(import.meta.url);
const frontend = path.resolve(path.dirname(self), "../../../../..");

if (!process.env.JITI_ALIAS) {
  void it("per-callback oauth client document route tests pass under jiti", () => {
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
  const { GET } = await import("@/app/oauth/[callbackId]/client.json/route");

  const call = (callbackId: string) =>
    GET(new Request(`https://skynetml.com/oauth/${callbackId}/client.json`), {
      params: Promise.resolve({ callbackId }),
    });

  void describe("GET /oauth/[callbackId]/client.json", () => {
    void it("describes a loopback client for one callback id", async () => {
      process.env.NEXT_PUBLIC_SITE_URL = "https://staging.skynetml.com";
      const response = await call("AbC-_12345xy");
      assert.equal(response.status, 200);
      assert.equal(response.headers.get("Cache-Control"), "public, max-age=3600");
      assert.deepEqual(await response.json(), {
        client_id: "https://staging.skynetml.com/oauth/AbC-_12345xy/client.json",
        client_name: "Skynet",
        client_uri: "https://staging.skynetml.com",
        redirect_uris: ["http://127.0.0.1/callback/AbC-_12345xy"],
        grant_types: ["authorization_code", "refresh_token"],
        response_types: ["code"],
        token_endpoint_auth_method: "none",
      });
    });

    for (const bad of ["short", "AbC-_12345xy0", "AbC-_1234.xy", "..%2F..%2Fxyz"]) {
      void it(`refuses the callback id ${bad}`, async () => {
        const response = await call(bad);
        assert.equal(response.status, 404);
      });
    }
  });
}
