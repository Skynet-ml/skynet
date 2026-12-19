import { afterEach, describe, expect, it } from "vitest";
import {
  appScheme,
  appUrlFromArgv,
  appWindowUrl,
  CONNECTORS_CALLBACK,
  hostedAppOrigin,
  LINK_CALLBACK,
  parseConnectorsCallback,
  parseLinkCallback,
  hostedDocsUrl,
  useAppScheme,
} from "../src/main/app-url";

describe("parseLinkCallback", () => {
  it("reads the code and the state of an approved link", () => {
    const state = "gAAAAABn_state+with/odd=chars==";
    const url = `${LINK_CALLBACK}?${new URLSearchParams({ code: "abc_-1", state })}`;
    expect(parseLinkCallback(url)).toEqual({ kind: "code", code: "abc_-1", state });
  });

  it("reads a declined link", () => {
    expect(parseLinkCallback("skynet://link/callback?error=access_denied&state=s")).toEqual({ kind: "denied", state: "s" });
  });

  it("reports other errors and a missing code or state", () => {
    expect(parseLinkCallback("skynet://link/callback?error=server_error")).toEqual({ kind: "error", error: "server_error", state: null });
    expect(parseLinkCallback("skynet://link/callback?code=c")).toEqual({ kind: "error", error: "invalid_request", state: null });
    expect(parseLinkCallback("skynet://link/callback?state=s")).toEqual({ kind: "error", error: "invalid_request", state: "s" });
  });

  it("ignores every other URL", () => {
    for (const url of [
      "skynet://link/callback/?code=c&state=s",
      "skynet://link/other?code=c&state=s",
      "skynet://evil/callback?code=c&state=s",
      "skynet://evil@link/callback?code=c&state=s",
      "skynet://link:1/callback?code=c&state=s",
      "skynet:link/callback?code=c&state=s",
      "https://link/callback?code=c&state=s",
      "not a url",
      "",
    ]) {
      expect(parseLinkCallback(url), url).toBeNull();
    }
  });
});

describe("parseConnectorsCallback", () => {
  const id = "00000000-0000-4000-8000-000000000000";

  const handle = "Zk3_q-9xV0aB1cD2eF3gH4iJ5kL6mN7oP8qR9sT0uVw";

  it("reads an authorized result with its connection and handle", () => {
    expect(parseConnectorsCallback(`${CONNECTORS_CALLBACK}?status=authorized&connection=${id}&handle=${handle}`)).toEqual({
      kind: "connectors-callback",
      status: "authorized",
      connection: id,
      handle,
      error: null,
    });
  });

  it("refuses an authorized result without a valid connection or handle", () => {
    for (const query of [
      `status=authorized&connection=${id}`,
      `status=authorized&handle=${handle}`,
      `status=authorized&connection=${id}&handle=`,
      `status=authorized&connection=${id}&handle=${"x".repeat(129)}`,
      `status=authorized&connection=${id}&handle=a%2Fb`,
      `status=authorized&connection=${id}&handle=a%20b`,
    ]) {
      expect(parseConnectorsCallback(`${CONNECTORS_CALLBACK}?${query}`), query).toBeNull();
    }
  });

  it("reads a failed result, with or without a connection, and never a handle", () => {
    expect(parseConnectorsCallback(`${CONNECTORS_CALLBACK}?status=failed&error=mcp_connection.declined`)).toEqual({
      kind: "connectors-callback",
      status: "failed",
      connection: null,
      handle: null,
      error: "mcp_connection.declined",
    });
    expect(
      parseConnectorsCallback(`${CONNECTORS_CALLBACK}?status=failed&connection=${id}&error=token.exchange_failed&handle=${handle}`),
    ).toEqual({
      kind: "connectors-callback",
      status: "failed",
      connection: id,
      handle: null,
      error: "token.exchange_failed",
    });
  });

  it("drops an error that is not a plain key", () => {
    for (const error of ["<b>hi</b>", "has space", "x".repeat(65), ""]) {
      const url = `${CONNECTORS_CALLBACK}?${new URLSearchParams({ status: "failed", error })}`;
      expect(parseConnectorsCallback(url)?.error, error).toBeNull();
    }
  });

  it("refuses a missing or unknown status", () => {
    expect(parseConnectorsCallback(`${CONNECTORS_CALLBACK}?connection=${id}`)).toBeNull();
    expect(parseConnectorsCallback(`${CONNECTORS_CALLBACK}?status=ok&connection=${id}`)).toBeNull();
    expect(parseConnectorsCallback(`${CONNECTORS_CALLBACK}?status=connected&connection=${id}`)).toBeNull();
    expect(parseConnectorsCallback(`${CONNECTORS_CALLBACK}?status=AUTHORIZED&connection=${id}&handle=h`)).toBeNull();
  });

  it("refuses a connection that is not a UUID", () => {
    for (const connection of ["1", "abc", `${id}x`, ` ${id}`, "", "../runs"]) {
      const url = `${CONNECTORS_CALLBACK}?${new URLSearchParams({ status: "authorized", connection, handle: "h" })}`;
      expect(parseConnectorsCallback(url), connection).toBeNull();
    }
  });

  it("refuses every other host, path and scheme", () => {
    for (const url of [
      "skynet://connectors/callback/?status=failed",
      "skynet://connectors/other?status=failed",
      "skynet://connector/callback?status=failed",
      "skynet://link/callback?status=failed",
      "skynet://evil@connectors/callback?status=failed",
      "skynet://connectors:1/callback?status=failed",
      "skynet:connectors/callback?status=failed",
      "https://connectors/callback?status=failed",
      "skynet://open",
      "not a url",
      "",
    ]) {
      expect(parseConnectorsCallback(url), url).toBeNull();
    }
  });

  it("does not take the link and open URLs", () => {
    expect(parseConnectorsCallback("skynet://link/callback?code=c&state=s")).toBeNull();
    expect(parseLinkCallback(`${CONNECTORS_CALLBACK}?status=authorized&connection=${id}&handle=h`)).toBeNull();
  });
});

describe("appUrlFromArgv", () => {
  it("finds the skynet:// URL a second instance received", () => {
    expect(appUrlFromArgv(["/Applications/Skynet.app/Contents/MacOS/Skynet", "skynet://link/callback?code=c"])).toBe(
      "skynet://link/callback?code=c",
    );
    expect(appUrlFromArgv(["/Applications/Skynet.app/Contents/MacOS/Skynet", "--flag"])).toBeNull();
  });
});

describe("the staging app's URL scheme", () => {
  afterEach(() => useAppScheme(null));

  it("picks skynet-staging only for a staging stamp", () => {
    expect(appScheme()).toBe("skynet");
    useAppScheme(" Staging\n");
    expect(appScheme()).toBe("skynet-staging");
    useAppScheme("production");
    expect(appScheme()).toBe("skynet");
    useAppScheme("staging");
    useAppScheme(null);
    expect(appScheme()).toBe("skynet");
  });

  it("handles only skynet-staging:// in the staging app", () => {
    useAppScheme("staging");
    expect(parseLinkCallback("skynet-staging://link/callback?code=c&state=s")).toEqual({ kind: "code", code: "c", state: "s" });
    expect(parseConnectorsCallback("skynet-staging://connectors/callback?status=failed&error=mcp_connection.declined")).toEqual({
      kind: "connectors-callback",
      status: "failed",
      connection: null,
      error: "mcp_connection.declined",
      handle: null,
    });
    expect(appUrlFromArgv(["Skynet Staging", "skynet-staging://link/callback?code=c"])).toBe("skynet-staging://link/callback?code=c");
    expect(parseLinkCallback(`${LINK_CALLBACK}?code=c&state=s`)).toBeNull();
    expect(parseConnectorsCallback(`${CONNECTORS_CALLBACK}?status=failed`)).toBeNull();
    expect(appUrlFromArgv(["Skynet Staging", "skynet://link/callback?code=c"])).toBeNull();
  });

  it("ignores skynet-staging:// and other schemes in the release app", () => {
    for (const scheme of ["skynet-staging", "skynet-dev", "evil"]) {
      expect(parseLinkCallback(`${scheme}://link/callback?code=c&state=s`), scheme).toBeNull();
      expect(parseConnectorsCallback(`${scheme}://connectors/callback?status=failed`), scheme).toBeNull();
      expect(appUrlFromArgv(["Skynet", `${scheme}://link/callback?code=c`]), scheme).toBeNull();
    }
  });
});

describe("appWindowUrl", () => {
  const app = "http://127.0.0.1:48120";

  it("keeps a URL that is already on the app's origin", () => {
    expect(appWindowUrl("http://127.0.0.1:48120/login?x=1", app)).toBe("http://127.0.0.1:48120/login?x=1");
  });

  it("moves a localhost URL on the app's port to the app's origin", () => {
    expect(appWindowUrl("http://localhost:48120/login", app)).toBe("http://127.0.0.1:48120/login");
    expect(appWindowUrl("http://localhost:48120/runs?a=b#c", app)).toBe("http://127.0.0.1:48120/runs?a=b#c");
  });

  it("refuses other ports, hosts, schemes and bad URLs", () => {
    expect(appWindowUrl("http://localhost:48100/health", app)).toBeNull();
    expect(appWindowUrl("http://example.com:48120/", app)).toBeNull();
    expect(appWindowUrl("https://127.0.0.1:48120/", app)).toBeNull();
    expect(appWindowUrl("not a url", app)).toBeNull();
  });
});

describe("hostedAppOrigin", () => {
  it("links a staging stamp to staging and everything else to production", () => {
    expect(hostedAppOrigin("staging\n")).toBe("https://staging.skynetml.com");
    expect(hostedAppOrigin(" Staging ")).toBe("https://staging.skynetml.com");
    expect(hostedAppOrigin("production")).toBe("https://skynetml.com");
    expect(hostedAppOrigin(null)).toBe("https://skynetml.com");
    expect(hostedAppOrigin("")).toBe("https://skynetml.com");
  });
});

describe("hostedDocsUrl", () => {
  const app = "http://127.0.0.1:48120";
  const hosted = "https://staging.skynetml.com";

  it("sends the app's docs pages to the hosted docs", () => {
    expect(hostedDocsUrl("http://127.0.0.1:48120/docs", app, hosted)).toBe(
      "https://staging.skynetml.com/docs",
    );
    expect(
      hostedDocsUrl(
        "http://127.0.0.1:48120/docs/he/mcp?x=1#setup",
        app,
        hosted,
      ),
    ).toBe("https://staging.skynetml.com/docs/he/mcp?x=1#setup");
    expect(
      hostedDocsUrl("http://localhost:48120/docs/quickstart", app, hosted),
    ).toBe("https://staging.skynetml.com/docs/quickstart");
    expect(hostedDocsUrl("http://127.0.0.1:48120/docs.md", app, hosted)).toBe(
      "https://staging.skynetml.com/docs.md",
    );
  });

  it("leaves other app pages and other origins alone", () => {
    expect(hostedDocsUrl("http://127.0.0.1:48120/", app, hosted)).toBeNull();
    expect(
      hostedDocsUrl("http://127.0.0.1:48120/docs-search?q=a", app, hosted),
    ).toBeNull();
    expect(
      hostedDocsUrl("http://127.0.0.1:48120/runs/docs", app, hosted),
    ).toBeNull();
    expect(
      hostedDocsUrl("http://127.0.0.1:48100/docs", app, hosted),
    ).toBeNull();
    expect(hostedDocsUrl("https://skynetml.com/docs", app, hosted)).toBeNull();
  });
});
