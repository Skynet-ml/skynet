/** Another agent app on this computer signs in to T3's MCP server through Skynet's door, as OpenClaw does. */
import assert from "node:assert/strict";
import { createHash, randomBytes } from "node:crypto";
import { createServer } from "node:http";
import { request } from "node:http";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { openLocalChat, type OutsideAppsState, type PhoneAccessState } from "../src/index.ts";
import { startTestSidecar } from "./harness.ts";

const RETURN = "http://127.0.0.1:9/callback";

async function until<T>(find: () => T | undefined | false, what: string): Promise<T> {
  for (let tries = 0; tries < 200; tries++) {
    const value = find();
    if (value) return value;
    await sleep(50);
  }
  assert.fail(`No ${what}.`);
}

const post = (url: string, body: unknown, headers: Record<string, string> = {}) =>
  fetch(url, { method: "POST", headers: { "content-type": "application/json", accept: "application/json, text/event-stream", ...headers }, body: JSON.stringify(body) });

/** `fetch` sets `Host` itself. */
const statusWithHost = (url: string, host: string) =>
  new Promise<number>((resolve, reject) => {
    const { hostname, port, pathname } = new URL(url);
    request({ hostname, port, path: pathname, headers: { host } }, (answer) => (answer.resume(), resolve(answer.statusCode!))).on("error", reject).end();
  });

const initialize = { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "Test app", version: "1" } } };

test("an app gets in only while the door is open and after the user's yes, and only to the tools", { timeout: 120_000 }, async () => {
  const { sidecar, baseDir } = await startTestSidecar();
  const stateFile = join(baseDir, "state.json");
  const file = join(baseDir, "skynet-outside-apps.json");
  const options = { httpBaseUrl: sidecar.httpBaseUrl, stateFile };
  let chat = await openLocalChat({ ...options, credential: sidecar.bootstrapToken });
  try {
    const states: OutsideAppsState[] = [];
    chat.outsideApps.watch((state) => states.push(state), assert.ifError);
    assert.deepEqual(states.at(-1), { enabled: false, url: null, portTaken: false, requests: [] });
    assert.equal(existsSync(file), false);

    await chat.outsideApps.setEnabled(true);
    const url = states.at(-1)!.url!;
    const { origin } = new URL(url);
    assert.equal(new URL(url).hostname, "127.0.0.1");
    assert.deepEqual(JSON.parse(readFileSync(file, "utf8")), { enabled: true, port: Number(new URL(url).port) });

    for (const path of ["/", "/connect-agent", "/api/auth/pairing-token", "/oauth/token", "/oauth/mcp/approval", "/oauth/mcp/decision", "/mcp/../api/auth/session"]) {
      assert.equal((await fetch(origin + path)).status, 404, path);
    }
    assert.equal((await post(`${origin}/oauth/mcp/decision`, {})).status, 404);
    assert.equal((await post(url, initialize, { origin: "https://example.invalid" })).status, 403);
    assert.equal(await statusWithHost(url, "example.invalid"), 421);
    assert.equal((await post(url, initialize)).status, 401);

    const metadata = (await (await fetch(`${origin}/.well-known/oauth-authorization-server`)).json()) as Record<string, string>;
    for (const name of ["authorization_endpoint", "token_endpoint", "registration_endpoint"]) assert.ok(metadata[name]!.startsWith(origin), name);
    const registered = await post(metadata["registration_endpoint"]!, { client_name: "Test app", redirect_uris: [RETURN], token_endpoint_auth_method: "none", grant_types: ["authorization_code", "refresh_token"], response_types: ["code"] });
    assert.equal(registered.status, 201, await registered.clone().text());
    const { client_id } = (await registered.json()) as { client_id: string };

    const ask = async (state: string) => {
      const verifier = randomBytes(32).toString("base64url");
      const query = new URLSearchParams({
        response_type: "code", client_id, redirect_uri: RETURN, state, resource: url,
        code_challenge: createHash("sha256").update(verifier).digest("base64url"), code_challenge_method: "S256",
      });
      const start = () => fetch(`${metadata["authorization_endpoint"]}?${query}`, { redirect: "manual" });
      const first = await start();
      const wait = first.headers.get("location")!;
      assert.ok(wait?.startsWith("/skynet/wait/"), `${first.status} ${wait}`);
      assert.equal((await start()).headers.get("location"), wait, "a reload asks once");
      const page = await fetch(origin + wait, { headers: { "accept-language": "he-IL" } });
      const text = await page.text();
      assert.ok(page.headers.get("refresh") && text.includes('dir="rtl"') && !/T3|script/.test(text));
      const open = await until(() => states.at(-1)!.requests[0], "request");
      assert.deepEqual([open.name, states.at(-1)!.requests.length], ["Test app", 1]);
      assert.ok(open.returnsTo.includes("127.0.0.1"), open.returnsTo);
      const back = async () => {
        assert.equal(states.at(-1)!.requests.length, 0);
        const location = (await fetch(origin + wait, { redirect: "manual" })).headers.get("location")!;
        assert.ok(location.startsWith(RETURN), location);
        assert.equal((await fetch(origin + wait)).status, 410);
        return new URL(location).searchParams;
      };
      return { id: open.id, verifier, back };
    };

    const no = await ask("one");
    await chat.outsideApps.deny(no.id);
    assert.equal((await no.back()).get("error"), "access_denied");
    await assert.rejects(chat.outsideApps.allow(no.id, "auto"), { code: "not_found" });

    const yes = await ask("two");
    await chat.outsideApps.allow(yes.id, "read-only");
    const answer = await yes.back();
    assert.equal(answer.get("state"), "two");
    const token = await fetch(metadata["token_endpoint"]!, {
      method: "POST",
      body: new URLSearchParams({ grant_type: "authorization_code", client_id, redirect_uri: RETURN, resource: url, code: answer.get("code")!, code_verifier: yes.verifier }),
    });
    assert.equal(token.status, 200, await token.clone().text());
    const { access_token } = (await token.json()) as { access_token: string };
    const signedIn = { authorization: `Bearer ${access_token}` };
    assert.equal((await post(url, initialize, signedIn)).status, 200);

    const access: PhoneAccessState[] = [];
    chat.phoneAccess.watch((state) => access.push(state), assert.ifError);
    const app = await until(() => access.at(-1)?.apps[0], "the app in the list");
    assert.equal(app.label, "Test app");
    assert.deepEqual([access.at(-1)!.devices, access.at(-1)!.computers], [[], []]);
    await chat.phoneAccess.revokeDevice(app.id);
    await until(() => access.at(-1)!.apps.length === 0, "the app to go");
    assert.equal((await post(url, initialize, signedIn)).status, 401);

    // The next start of the engine opens the same address again, or tells that another program has it.
    await chat.close();
    await assert.rejects(fetch(url));
    const other = createServer().listen(Number(new URL(url).port), "127.0.0.1");
    await new Promise((resolve) => other.once("listening", resolve));
    chat = await openLocalChat({ ...options, credential: sidecar.bootstrapToken });
    chat.outsideApps.watch((state) => states.push(state), assert.ifError);
    await until(() => states.at(-1)!.portTaken, "the problem");
    assert.deepEqual([states.at(-1)!.enabled, states.at(-1)!.url], [true, null]);
    await assert.rejects(chat.outsideApps.setEnabled(true), { reason: "port_taken" });
    await new Promise((resolve) => other.close(resolve));
    await chat.outsideApps.setEnabled(true);
    assert.equal(states.at(-1)!.url, url);

    await chat.outsideApps.setEnabled(false);
    assert.deepEqual(states.at(-1), { enabled: false, url: null, portTaken: false, requests: [] });
    await assert.rejects(fetch(url));
  } finally {
    await chat.close();
    await sidecar.stop();
  }
});
