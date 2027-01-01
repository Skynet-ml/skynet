/*
 * node --test cannot load .tsx, so this runs through jiti (mcp-servers.render.test.ts
 * spawns it inside `npm run test:unit`).
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { setClientLocale } from "@/shared/lib/runtime-locale";
import type { CliMcpStatus, McpClientInfo } from "../lib/mcp-api";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { CliServer } = await import("./McpServers");
const { McpAppGrid } = await import("./McpAppDialog");
const { ConnectedMcpAppsList } = await import("./ConnectedMcpApps");
const { CliAccessChoice } = await import("@/features/mcp-consent/components/CliAccessChoice");

setClientLocale("en");
const LOCAL = "http://127.0.0.1:48100/cli-mcp";
const PUBLIC = "https://relay.example.com/cli-mcp";
const noop = () => undefined;

const status = (patch: Partial<CliMcpStatus> = {}): CliMcpStatus => ({
  enabled: true,
  url: LOCAL,
  optimization_url: "http://127.0.0.1:48100/remote-mcp",
  public_url: null,
  tunnel: { available: true, enabled: false, state: "off", message: null },
  ...patch,
});

/** Whether each switch or button in the markup is disabled, in order. */
const disabled = (html: string, pattern: RegExp) =>
  [...html.matchAll(pattern)].map(([tag]) => / disabled=""/.test(tag));
const switches = (value: CliMcpStatus) =>
  disabled(
    renderToStaticMarkup(
      <CliServer status={value} busy={false} onEnabled={noop} onTunnel={noop} onUse={noop} />,
    ),
    /<button[^>]*role="switch"[^>]*>/g,
  );

void describe("CLI-control server", () => {
  void it("the public address needs the server on and a relay", () => {
    assert.deepEqual(switches(status()), [false, false]);
    assert.deepEqual(switches(status({ enabled: false })), [false, true]);
    const off = { available: false, enabled: false, state: "off", message: null } as const;
    assert.deepEqual(switches(status({ tunnel: off })), [false, true]);
  });

  void it("a public address that is on can always turn off", () => {
    const tunnel = { available: false, enabled: true, state: "error", message: null } as const;
    assert.deepEqual(switches(status({ enabled: false, tunnel })), [false, false]);
  });
});

void describe("app picker", () => {
  const grid = (publicUrl: string | null) =>
    disabled(
      renderToStaticMarkup(
        <McpAppGrid urls={{ local: LOCAL, public: publicUrl }} onPick={noop} />,
      ),
      /<button[^>]*>/g,
    ).filter(Boolean).length;

  void it("cloud apps are off until the Mac has a public address", () => {
    assert.equal(grid(null), 6);
    assert.equal(grid(PUBLIC), 0);
  });
});

void describe("connected apps", () => {
  const client = (patch: Partial<McpClientInfo>): McpClientInfo => ({
    id: "c1",
    name: "Example agent",
    server: "cli",
    scopes: ["chats:read", "chats:control"],
    permission_mode: "supervised",
    created_at: "2026-10-01T10:00:00Z",
    last_used_at: null,
    expires_at: null,
    ...patch,
  });
  const list = (clients: McpClientInfo[]) =>
    renderToStaticMarkup(
      <ConnectedMcpAppsList clients={clients} revoking={null} onRevoke={noop} />,
    );

  void it("shows the name and a revoke button for each app", () => {
    const html = list([client({}), client({ id: "c2", name: "Second agent" })]);
    assert.ok(html.includes("Example agent") && html.includes("Second agent"));
    assert.equal(html.match(/<button/g)?.length, 2);
  });

  void it("shows no button when no app is connected", () => {
    assert.ok(!list([]).includes("<button"));
  });
});

void describe("consent for CLI control", () => {
  const choice = (access: "read" | "control") =>
    renderToStaticMarkup(
      <CliAccessChoice
        access={access}
        onAccessChange={noop}
        modes={["supervised", "auto_accept_edits", "auto", "full_access"]}
        mode="supervised"
        onModeChange={noop}
        disabled={false}
      />,
    );

  void it("offers a permission mode only with control", () => {
    assert.equal(choice("read").match(/type="radio"/g)?.length, 2);
    assert.equal(choice("control").match(/type="radio"/g)?.length, 6);
  });
});
