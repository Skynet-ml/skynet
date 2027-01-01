import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import test from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const srcUrl = new URL("../../../", import.meta.url).href;
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      return { shortCircuit: true, url: new URL(`${specifier.slice(2)}.ts`, srcUrl).href };
    }
    return nextResolve(specifier, context);
  },
});
const localModels = await import("../../local-runtime/lib/local-models.ts");

const panel = "GeneralistPanel.tsx";
const tree = ts.createSourceFile(
  panel,
  readFileSync(new URL(`./${panel}`, import.meta.url), "utf8"),
  ts.ScriptTarget.Latest,
  true,
  ts.ScriptKind.TSX,
);

// The expression a JSX attribute of the panel's one Composer holds.
function composerAttribute(name: string): ts.Expression {
  let found: ts.Expression | undefined;
  const visit = (node: ts.Node) => {
    if (
      (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) &&
      node.tagName.getText(tree) === "Composer"
    ) {
      for (const attr of node.attributes.properties)
        if (ts.isJsxAttribute(attr) && attr.name.getText(tree) === name) {
          const init = attr.initializer;
          if (init && ts.isJsxExpression(init)) found = init.expression;
        }
    }
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.ok(found, `the Composer's ${name}`);
  return found;
}

// The value of one of the panel's constants, with `context` as its scope.
function panelConst(name: string, context: Record<string, unknown>): unknown {
  let found: ts.Expression | undefined;
  const visit = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node) && node.name.getText(tree) === name) found = node.initializer;
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.ok(found, `the panel's ${name}`);
  const code = ts.transpileModule(`(${found.getText(tree)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const scope = { React: { useMemo: (make: () => unknown) => make() }, ...context };
  return new Function(...Object.keys(scope), `return ${code}`)(...Object.values(scope));
}

const usage = { usedTokens: 1_200, contextWindow: 200_000 };
const contextCompact = {
  onCompact: () => {},
  blocked: null,
  compacting: false,
  lastCompactedAt: null,
};
const meterProps: unknown[] = [];

test("the bar under the box shows context, permissions and the model, in the setup chat too (SKY-736)", () => {
  meterProps.length = 0;
  const code = ts.transpileModule(`(${composerAttribute("barEnd").getText(tree)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
  }).outputText;
  // `setupChat` is not in this context, so a slot that depends on it throws.
  const context: Record<string, unknown> = {
    React,
    agent: { contextUsage: usage },
    shownCompact: contextCompact,
    idleCompact: null,
    inPlanMode: false,
    openingChat: false,
    trustMode: "auto",
    chatModes: [],
    allowedModes: [],
    modePolicy: null,
    modeLimits: [],
    checkModeLimits: () => {},
    setTrustMode: () => {},
    autoReview: true,
    availableChatModes: () => [],
    ChatContextUsage: (props: unknown) => {
      meterProps.push(props);
      return React.createElement("span", { "data-meter": "" });
    },
    ChatModeControl: () => React.createElement("span", { "data-mode": "" }),
    modelMenuNode: React.createElement("span", { "data-model-menu": "" }),
  };
  const slot = new Function(...Object.keys(context), `return ${code}`)(...Object.values(context));
  assert.equal(
    renderToStaticMarkup(slot as React.ReactElement),
    '<span data-meter=""></span><span data-mode=""></span><span data-model-menu=""></span>',
  );
  assert.deepEqual(meterProps, [{ usage, compact: contextCompact }]);
  assert.equal((meterProps[0] as { usage: unknown }).usage, usage, "the chat's own report");
  // While a picked chat loads, the numbers and the plan mode are of the chat before it.
  const opening = { ...context, openingChat: true, inPlanMode: true };
  assert.equal(
    renderToStaticMarkup(
      new Function(...Object.keys(opening), `return ${code}`)(...Object.values(opening)),
    ),
    '<span data-mode=""></span><span data-model-menu=""></span>',
  );
});

test("the compact button of a CLI chat sends the CLI's /compact, and shows only if the CLI has it", () => {
  const sent: string[] = [];
  const shown = (cliProvider: string | null, commands: unknown[], rewinding = false, maySend = true) =>
    panelConst("shownCompact", {
      maySend,
      cliProvider,
      cliCompacts: panelConst("cliCompacts", { slash: { commands } }),
      contextCompact: { ...contextCompact, blocked: "short" },
      agentSend: (text: string) => sent.push(text),
      rewinding,
      refusesCli: () => false,
    }) as typeof contextCompact | null;
  const compact = { name: "compact", send: true };
  assert.equal(shown(null, [])?.onCompact, contextCompact.onCompact, "Skynet's own chat");
  assert.equal(shown("codex", [{ name: "review", send: true }]), null);
  shown("codex", [compact])?.onCompact();
  assert.deepEqual(sent, ["/compact"]);
  assert.equal(shown("codex", [compact], true)?.blocked, "turn");
  assert.equal(shown("codex", [compact], false, false), null, "a link that only reads has no button");
});

test("a message joins the running turn unless its CLI cannot steer or plan mode differs", () => {
  const steers = (
    caps: string[] | null,
    { webChat = false, inPlanMode = false, takesPlans = false, turnModel = "" } = {},
  ) => {
    const asked: string[] = [];
    const value = panelConst("turnSteers", {
      webChat,
      inPlanMode,
      midTurn: { takesPlans },
      agent: { turnModel },
      cliModel: "picked",
      hostCliCapabilities: (model: string) => {
        asked.push(model);
        return caps && new Set(caps);
      },
    });
    return [Boolean(value), ...asked];
  };
  assert.deepEqual(steers(["steer"]), [true, "picked"]);
  assert.deepEqual(steers([]), [false, "picked"]);
  // The turn that runs decides, not a model picked after it started.
  assert.deepEqual(steers([], { turnModel: "running" }), [false, "running"]);
  // Skynet's own agents all steer.
  assert.equal(steers(null)[0], true);
  assert.equal(steers(["steer"], { inPlanMode: true })[0], false);
  assert.equal(steers(["steer"], { inPlanMode: true, takesPlans: true })[0], true);
});

test("the plain web chat, and no other chat, shows the cloud cost notice for its own workspace", () => {
  const found: ts.JsxExpression[] = [];
  const visit = (node: ts.Node) => {
    if (ts.isJsxExpression(node) && node.getText(tree).includes("<CloudCostNotice")) found.push(node);
    else ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.equal(found.length, 1, "one cost notice");
  const code = ts.transpileModule(`(${found[0].expression?.getText(tree)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
  }).outputText;
  const shownWorkspace = { repository: "acme/shop" };
  const render = (webChat: boolean, setupChat: boolean) => {
    const given: unknown[] = [];
    const context: Record<string, unknown> = {
      React,
      webChat,
      setupChat,
      CHAT_COLUMN: "column",
      agentConversationId: "chat-1",
      shownWorkspace,
      CloudCostNotice: (props: unknown) => {
        given.push(props);
        return null;
      },
    };
    const slot = new Function(...Object.keys(context), `return ${code}`)(...Object.values(context));
    renderToStaticMarkup(React.createElement(React.Fragment, null, slot));
    return given;
  };
  assert.deepEqual(render(true, false), [{ chatId: "chat-1", workspace: shownWorkspace }]);
  assert.deepEqual(render(true, true), []);
  assert.deepEqual(render(false, false), []);
});

test("the composer gets the draft originals that Send sends, and none in a web chat", () => {
  const code = ts.transpileModule(`(${composerAttribute("originals").getText(tree)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const pick = (webChat: boolean) =>
    new Function("webChat", "draftOriginals", `return ${code}`)(webChat, "draft");
  assert.equal(pick(false), "draft");
  assert.equal(pick(true), undefined);
});

// The initializer of the panel's one `const <name> = ...`.
function declaration(name: string): string {
  const found: string[] = [];
  const visit = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node) && node.name.getText(tree) === name && node.initializer)
      found.push(node.initializer.getText(tree));
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.equal(found.length, 1, `one ${name}`);
  return found[0];
}

test("the draft originals are the shown originals of the draft's own files", () => {
  const names = ["draftFiles", "shownOriginals", "draftOriginals"];
  const code = ts.transpileModule(
    `${names.map((n) => `const ${n} = ${declaration(n)};`).join("\n")}\nreturn draftOriginals;`,
    { compilerOptions: { target: ts.ScriptTarget.ES2022 } },
  ).outputText;
  const files = [{ name: "a.pdf", text: "" }];
  const asked: unknown[] = [];
  const context: Record<string, unknown> = {
    React: { useMemo: (make: () => unknown) => make() },
    draft: "the draft",
    splitPastes: (text: string) => ({ files: text === "the draft" ? files : [] }),
    chatMedia: {
      shownOriginals: (given: unknown) => {
        asked.push(given);
        return "shown";
      },
    },
  };
  const result = new Function(...Object.keys(context), code)(...Object.values(context));
  assert.equal(result, "shown");
  assert.deepEqual(asked, [files]);
  assert.equal(asked[0], files, "the same array as the one draft-files memo");
});

test("/model treats a local CLI row as one, so fast mode stays where its CLI takes it", () => {
  const code = ts.transpileModule(`return ${declaration("cliRow")};`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const context: Record<string, unknown> = {
    menuModelGroup: localModels.menuModelGroup,
    isHostCliModelId: localModels.isHostCliModelId,
  };
  const cliRow = (value: string) => {
    const picked = { value, label: value, supports_fast: true };
    return new Function(...Object.keys(context), "value", "picked", code)(
      ...Object.values(context),
      value,
      picked,
    );
  };
  assert.equal(cliRow("codex-cli/gpt-6"), true);
  assert.equal(cliRow("claude-code/claude-opus-5-5"), true);
  assert.equal(cliRow("openrouter/openai/gpt-5.5"), false);
});
