/**
 * The web page and the server apply the same agent patch in the same way (SKY-1718).
 *
 * The page applies a patch in the pulse handler of the wizard. This test runs the handler and the
 * reducer from the source file, because a hook cannot run here. `test_phone_setup.py` reads the
 * same cases for the server.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";

import ts from "typescript";

const srcUrl = new URL("../../../", import.meta.url).href;
const contractUrl = new URL("../../../../../contracts/run-setup/", import.meta.url);
const wizardUrl = new URL("./use-unified-wizard.tsx", import.meta.url);

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      return { shortCircuit: true, url: new URL(`${specifier.slice(2)}.ts`, srcUrl).href };
    }
    if (specifier.startsWith(".") && !specifier.endsWith(".ts")) {
      return { shortCircuit: true, url: new URL(`${specifier}.ts`, context.parentURL).href };
    }
    return nextResolve(specifier, context);
  },
});

const wizard = await import("../lib/wizard-v2.ts");

const text = readFileSync(wizardUrl, "utf8");
const tree = ts.createSourceFile("wizard.tsx", text, ts.ScriptTarget.ES2022, true, ts.ScriptKind.TSX);

/** Compile one part of the wizard's source with the names that it uses. */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
function compile(node: ts.Node | undefined, names: Record<string, unknown>): any {
  assert.ok(node, "the wizard's source has the part");
  const code = ts.transpileModule(`(${node.getText(tree)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  return new Function(...Object.keys(names), `return ${code}`)(...Object.values(names));
}

/** Find the first node of the wizard's source that passes a check. */
function find(check: (node: ts.Node) => boolean, from: ts.Node = tree): ts.Node | undefined {
  return check(from) ? from : ts.forEachChild(from, (child) => find(check, child));
}

const handlerCall = find(
  (node) => ts.isCallExpression(node) && node.expression.getText(tree) === "useAgentPulse",
) as ts.CallExpression | undefined;
const handler = handlerCall?.arguments[1];
const reducer = compile(
  find((node) => ts.isFunctionDeclaration(node) && node.name?.text === "reducer"),
  wizard as unknown as Record<string, unknown>,
);

type State = Record<string, unknown>;

/** Apply one agent patch as the open page does. */
function applied(state: State, patch: State): State {
  let next = state;
  const dispatch = (action: object) => {
    next = reducer(next, action);
  };
  const slice = (name: string) => (value: object) => dispatch({ type: "patch", slice: name, patch: value });
  const patchOptimizer = slice("optimizer");
  compile(handler, {
    ...wizard,
    state,
    wizardCtx: { state: patch, agentPulseLog: [] },
    pulseKeysAfter: () => Object.keys(patch),
    agentPulseTick: 1,
    appliedPulseRef: { current: 0 },
    editedRef: { current: false },
    setAppliedPulse: () => {},
    noteAgentWrite: () => {},
    ASCENT_TOML: "ascent.toml",
    emptyModelConfig: () => ({ name: "", token_source: "managed" }),
    patchMeta: slice("meta"),
    patchTask: slice("task"),
    patchInputs: slice("inputs"),
    patchOptimizer,
    patchWorkspace: slice("workspace"),
    setWorkspaceFile: (path: string, value: string | null) => dispatch({ type: "file", path, text: value }),
    // A web run on Skynet's server; only a This Mac run also moves the "No limit" choice.
    writeAgentLimit: (cents: number | null) => patchOptimizer({ maxCostCents: cents }),
  })();
  return next;
}

interface Contract {
  keys: string[];
  refusedInPhoneChat: string[];
  cases: Array<{ name: string; state?: Record<string, object>; patch: State; result: Record<string, object> }>;
}

const read = <T>(file: string): T => JSON.parse(readFileSync(new URL(file, contractUrl), "utf8")) as T;

test("the contract lists each patch key that the open page applies", () => {
  const keys: string[] = [];
  const visit = (node: ts.Node) => {
    if (ts.isCaseClause(node) && ts.isStringLiteral(node.expression)) keys.push(node.expression.text);
    ts.forEachChild(node, visit);
  };
  assert.ok(handler);
  visit(handler);
  assert.deepEqual(read<Contract>("agent-patch.json").keys, keys);
});

test("the contract lists each patch key that the page applies outside the handler", () => {
  const page = readFileSync(new URL("../components/v2/UnifiedWizard.tsx", import.meta.url), "utf8");
  const pageKeys = [...page.matchAll(/wizardCtx\??\.state\.(\w+)/g)].map((match) => match[1]);
  const { keys, refusedInPhoneChat } = read<Contract>("agent-patch.json");
  assert.deepEqual(
    pageKeys.filter((key) => !keys.includes(key)),
    refusedInPhoneChat,
  );
});

test("each agent patch gives its setup in the open page", async (t) => {
  const { base } = read<{ base: Record<string, object> }>("cases.json");
  for (const entry of read<Contract>("agent-patch.json").cases) {
    await t.test(entry.name, () => {
      const start = { ...base };
      for (const [part, fields] of Object.entries(entry.state ?? {})) start[part] = { ...base[part], ...fields };
      const after = JSON.parse(JSON.stringify(applied(start, entry.patch))) as Record<string, object>;
      const changed = Object.keys(after).filter(
        (part) => JSON.stringify(after[part]) !== JSON.stringify(start[part]),
      );
      assert.deepEqual(Object.fromEntries(changed.map((part) => [part, after[part]])), entry.result);
    });
  }
});
