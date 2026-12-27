import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import path from "node:path";
import { test } from "node:test";
import * as React from "react";
import { createJiti } from "jiti";

// The component graph pulls in stylesheets that Node cannot load.
registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css")
      ? { format: "module", source: "", shortCircuit: true }
      : next(url, context),
});
// Modules that render JSX at load time read the global React.
(globalThis as { React?: typeof React }).React = React;
const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: {
    // The bundled packages of scripts/test-preload.cjs.
    ...JSON.parse(process.env.SKYNET_TEST_ALIASES ?? "{}"),
    "@/": `${path.join(process.cwd(), "src")}/`,
  },
});

const { default: ChatPage } = await jiti.import<{ default: () => React.ReactNode }>("./page");

test("/chat sends the user home when the chat feature is off", (t) => {
  t.after(() => delete process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT);
  process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = "0";
  assert.throws(
    () => ChatPage(),
    (e: unknown) => String((e as { digest?: string }).digest).split(";")[2] === "/",
  );

  process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = "1";
  assert.doesNotThrow(() => ChatPage());
});
