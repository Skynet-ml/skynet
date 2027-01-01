/** The engine gets the present settings of a user, and only while the user is in a chat of the engine. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import { JSDOM } from "jsdom";
import * as React from "react";
import type { PermissionMode } from "@/features/local-engine/types";

const dom = new JSDOM("<!doctype html><div id=root></div>");
const sent: unknown[] = [];
Object.assign(globalThis, { window: dom.window, document: dom.window.document, IS_REACT_ACT_ENVIRONMENT: true, sent });
const engine = `data:text/javascript,${encodeURIComponent(`
  export const engineCall = async (...args) => { sent.push(args); throw new Error("off"); };
  export const isEngineChat = (id) => id === "engine";
  export const watchEngineChats = () => () => {};`)}`;
const modules = new Map([
  ["@/features/local-engine", engine],
  ["@/shared/lib/paired-may", "data:text/javascript,export const pairedMay = () => true;"],
]);
registerHooks({
  resolve: (specifier, context, next) => {
    const url = modules.get(specifier);
    return url ? { shortCircuit: true, url } : next(specifier, context);
  },
});
const { createRoot } = await import("react-dom/client");
// @ts-expect-error TS5097: node loads the .ts source directly
const { useEngineChatSettings } = await import("./use-engine-chat-settings.ts");

after(() => dom.window.close());

test("a change of a setting reaches the engine one time", async () => {
  const root = createRoot(dom.window.document.getElementById("root")!);
  const View = (props: { chat: string | null; mode: PermissionMode; compact: boolean; background: boolean }) => {
    useEngineChatSettings(props.chat, props.mode, props.compact, props.background);
    return null;
  };
  const show = async (chat: string | null, mode: PermissionMode, compact: boolean, background = false) => {
    sent.length = 0;
    await React.act(async () => root.render(React.createElement(View, { chat, mode, compact, background })));
    return [...sent];
  };
  const change = (permissionMode: PermissionMode, idleCompaction: string, backgroundCompaction = false) => [["chatSettings", "change", { permissionMode, idleCompaction, backgroundCompaction }]];
  assert.deepEqual(await show(null, "auto", true), []);
  assert.deepEqual(await show("hosted", "auto", true), []);
  assert.deepEqual(await show("engine", "auto", true), change("auto", "onReturn"));
  assert.deepEqual(await show("engine", "auto", true), []);
  assert.deepEqual(await show("engine", "auto", false), change("auto", "off"));
  assert.deepEqual(await show("engine", "full-access", false), change("full-access", "off"));
  assert.deepEqual(await show("engine", "full-access", false, true), change("full-access", "off", true));
  await React.act(async () => root.unmount());
});
