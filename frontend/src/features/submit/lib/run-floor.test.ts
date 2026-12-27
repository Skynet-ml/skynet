import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { python } from "@codemirror/lang-python";
import type { Tree } from "@lezer/common";
import { parser } from "@lezer/python";

const srcUrl = new URL("../../../", import.meta.url).href;
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      return { shortCircuit: true, url: new URL(`${specifier.slice(2)}.ts`, srcUrl).href };
    }
    return nextResolve(specifier, context);
  },
});

const {
  DEFAULT_LIMIT_CENTS,
  RUN_LEASE_CENTS,
  RUN_SPARE_CENTS,
  aggregateTokenSource,
  callHoldKey,
  declaredMetricModel,
  metricModelUnpriced,
  scanMetricModel,
  scanMetricDeclarations,
  runFloor,
  runModels,
  startingLimitCents,
  storedMetricModel,
} = await import("./run-floor.ts");

const parityCases = JSON.parse(
  readFileSync(
    new URL(
      "../../../../../backend/core/service_gateway/optimization/unified/tests/metric_model_parity.json",
      import.meta.url,
    ),
    "utf8",
  ),
) as {
  code: string;
  expected: { uses: boolean; names: string[]; omitted: boolean; unsafe: boolean };
  python_syntax_error?: boolean;
}[];
for (const { code, expected, python_syntax_error } of parityCases) {
  test(`shared scan parity: ${code}`, () => {
    const scan = scanMetricDeclarations(code);
    if (python_syntax_error) {
      const model = scanMetricModel(code, "reflection");
      assert.equal(model.uses, true);
      assert.equal(model.name, null);
      assert.ok(scan.unsafe || model.unknown);
    } else {
      assert.deepEqual(scan, expected);
    }
  });
}

test("the bare parser reads metric code exactly as the editor's parser does", () => {
  const editorParser = python().language.parser;
  const nodes = (tree: Tree) => {
    const found: string[] = [];
    tree.iterate({ enter: (node) => void found.push(`${node.name} ${node.from}-${node.to}`) });
    return found.join("\n");
  };
  for (const { code } of parityCases) {
    // Each cut is what the user has typed so far, mostly with syntax errors.
    for (const input of [code, code.slice(0, code.length / 2), code.slice(0, -1)]) {
      assert.equal(nodes(parser.parse(input)), nodes(editorParser.parse(input)), input);
    }
  }
});

test("a stored metric model survives only when the code names it or the scanner cannot read the code", () => {
  const stored = { name: "old/judge" };
  assert.equal(storedMetricModel(null, "llm(model='old/judge')"), null);
  // Without model= the metric uses the reflection model, so the stored model must not be sent.
  assert.equal(storedMetricModel(stored, "llm('x')"), null);
  assert.equal(storedMetricModel(stored, "llm('x', model=None)"), null);
  assert.equal(storedMetricModel(stored, "def score(i, o): return 1"), null);
  // Code the scanner cannot read may still call llm, so the stored model stays.
  assert.equal(storedMetricModel(stored, "def broken("), stored);
  assert.equal(storedMetricModel(stored, "llm('x', model='old/judge')"), stored);
  assert.equal(storedMetricModel(stored, "llm('x', model='new/judge')"), null);
  assert.equal(storedMetricModel(stored, "llm(model='old/judge'); llm(model='new/judge')"), null);
});

test("reuses a scan for identical input", () => {
  const first = scanMetricModel("llm(model='cached')", "r");
  assert.strictEqual(scanMetricModel("llm(model='cached')", "r"), first);
  assert.notStrictEqual(scanMetricModel("llm(model='cached')", "other"), first);
});

test("syntax errors make the model estimate unknown and unpriced", () => {
  const scan = scanMetricModel("def broken(");
  assert.equal(scan.unknown, true);
  assert.equal(scan.uses, true);
  assert.equal(scanMetricModel("@decorator\n").unknown, true);
  assert.equal(runFloor({ boxHoldCents: 0, callHoldCents: [], unknownModel: true }).unpriced, true);
});

test("invalid named Unicode escapes never produce a priced model", () => {
  const code = "llm(model='a\\N{NOT A NAME}b')";
  const scan = scanMetricDeclarations(code);
  const model = scanMetricModel(code, "r");
  assert.equal(model.uses, true);
  assert.equal(model.name, null);
  assert.ok(scan.unsafe || model.unknown);
});

test("unsafe and unknown metric scans make the floor unpriced", () => {
  for (const code of ["llm(model=choice)", "llm(model='a\\N{NOT A NAME}b')", "def broken("]) {
    assert.equal(metricModelUnpriced(code), true);
    assert.equal(
      runFloor({ boxHoldCents: 10, callHoldCents: [1], unknownModel: metricModelUnpriced(code) })
        .unpriced,
      true,
    );
  }
  assert.equal(metricModelUnpriced("llm(model='judge')"), false);
  assert.equal(metricModelUnpriced(""), scanMetricModel("").unknown ?? false);
});

test("helper bindings are unsafe in every scope", () => {
  for (const prefix of ["", "from openascent import llm\n"]) {
    const code =
      prefix + "def helper(llm): return llm\ndef score(): return llm('x', model='openai/a')";
    assert.deepEqual(scanMetricModel(code), { uses: true, name: null });
  }
  for (const local of [
    "def helper():\n llm = other\n return llm('local')",
    "helper = lambda llm: llm('local')",
  ]) {
    assert.deepEqual(scanMetricModel(local + "\ndef score(): return llm('x', model='openai/a')"), {
      uses: true,
      name: null,
    });
  }
});

test("positional model variable does not hide the keyword", () => {
  assert.deepEqual(scanMetricModel("llm(model, model='anthropic/expensive')"), {
    uses: true,
    name: "anthropic/expensive",
  });
});

test("module keyword names are not value uses", () => {
  for (const code of ["import openascent\nf(openascent=1)\nllm(model='a')"]) {
    assert.deepEqual(scanMetricModel(code), { uses: true, name: "a" });
  }
});

test("global helper rebinding is unsafe", () => {
  const code =
    "from openascent import llm\ndef f():\n global llm\n llm = partial(llm)\nllm(model='a')";
  assert.deepEqual(scanMetricModel(code), { uses: true, name: null });
});

test("omitted model conflicts with a distinct declared model", () => {
  const optimizer = {
    choice: "gepa" as const,
    taskModel: null,
    reflectionModel: { name: "openai/r" },
    extraReflectionModels: [],
  };
  for (const suffix of ["llm('again')", "llm('again', model=None)"]) {
    const code = "llm('judge', model='anthropic/a')\n" + suffix;
    assert.equal(runModels(optimizer, true, code).at(-1)?.name, "openai/r");
    assert.equal(
      runModels({ ...optimizer, reflectionModel: { name: "anthropic/a" } }, true, code).at(-1)
        ?.name,
      "anthropic/a",
    );
  }
});

test("dynamic helper access is unsafe", () => {
  for (const expr of [
    "getattr(openascent, 'llm')",
    "globals()['llm']",
    "vars(openascent)['llm']",
    "openascent.__dict__['llm']",
    "openascent",
  ]) {
    assert.deepEqual(scanMetricModel("import openascent\nx = " + expr + "\nllm(model='a')"), {
      uses: true,
      name: null,
    });
  }
});

test("keyword names do not hide metric declarations", () => {
  const code =
    "from openascent import llm\ndef score(c):\n f(llm=1)\n return llm('x', model='openai/gpt-4.1-mini')";
  assert.deepEqual(scanMetricModel(code), { uses: true, name: "openai/gpt-4.1-mini" });
});

test("rebound helpers are unsafe", () => {
  for (const code of [
    "from openascent import llm\nllm = partial(llm, model='a')\nllm('x', model='a')",
    "from openascent import llm as judge\njudge = partial(judge, model='a')\njudge('x', model='a')",
    "from openascent import *\nllm = partial(llm, model='a')\nllm('x', model='a')",
    "llm = partial(llm, model='a')\nllm('x', model='a')",
    "from openascent import llm as judge\njudge = other\njudge('x', model='a')",
  ])
    assert.deepEqual(scanMetricModel(code), { uses: true, name: null });
});

test("finds declarations on an unimported injected helper", () => {
  assert.equal(
    declaredMetricModel("def score(i):\n    return llm(i, model='openai/judge')"),
    "openai/judge",
  );
  for (const code of [
    "llm = 'x'\nllm(model='a')",
    "def llm(x): return x\nllm(model='a')",
    "def score(llm): return llm(model='a')",
    "from other import foo as llm\nllm(model='a')",
    "import other as llm\nllm(model='a')",
    "for llm in items: pass\nllm(model='a')",
    "match x:\n    case llm: pass\nllm(model='a')",
  ]) {
    assert.equal(declaredMetricModel(code), null);
  }
  for (const code of [
    "x = llm\nllm(model='a')",
    "llm(**options)",
    "llm(model=choice)",
    "llm(model='a'); llm(model='b')",
  ]) {
    assert.equal(declaredMetricModel(code), null);
  }
});

test("the floor is the boxes' opening holds plus a dollar of spare, with no lease on top", () => {
  const floor = runFloor({ boxHoldCents: 18.08, callHoldCents: [4.6, 0.3, null] });

  assert.equal(RUN_SPARE_CENTS, 100);
  assert.equal(RUN_LEASE_CENTS, 100);
  assert.deepEqual(floor, {
    boxHoldCents: 19,
    spareCents: 100,
    floorCents: 119,
    unpriced: true,
  });
});

test("a model whose one call holds more than the spare raises the spare to that hold", () => {
  assert.equal(
    runFloor({ boxHoldCents: 19, callHoldCents: [134.15] }).floorCents,
    19 + 135,
  );
});

test("unknown holds still leave the spare as the floor", () => {
  assert.equal(runFloor({ boxHoldCents: null, callHoldCents: [] }).floorCents, RUN_SPARE_CENTS);
});

test("a local run has no lease minimum, so its floor is the boxes and the spare", () => {
  const globals = globalThis as { window?: unknown };
  const previous = globals.window;
  globals.window = { __APP_ENV__: { localMode: true } };
  try {
    const floor = runFloor({ boxHoldCents: 18.08, callHoldCents: [4.6] });
    assert.equal(floor.floorCents, 19 + RUN_SPARE_CENTS);
  } finally {
    globals.window = previous;
  }
});

test("a fresh budget starts at the default limit unless the floor or server minimum is higher", () => {
  assert.equal(startingLimitCents(119), DEFAULT_LIMIT_CENTS);
  assert.equal(startingLimitCents(812.4), 813);
  assert.equal(startingLimitCents(119, 640), 640);
});

test("a call hold is keyed by who pays for the model", () => {
  assert.notEqual(callHoldKey("m", "managed"), callHoldKey("m", "byok"));
});

test("the job is BYOK only when every named model is", () => {
  const model = (name: string, token_source: "managed" | "byok") =>
    ({ name, token_source }) as Parameters<typeof aggregateTokenSource>[0][number];
  assert.equal(aggregateTokenSource([model("a", "byok"), model("b", "byok")]), "byok");
  assert.equal(aggregateTokenSource([model("a", "byok"), model("b", "managed")]), "managed");
  assert.equal(aggregateTokenSource([model("", "managed"), model("a", "byok")]), "byok");
  assert.equal(aggregateTokenSource([]), "managed");
});

test("a calling metric uses the reflection model for the run floor", () => {
  const task = { name: "anthropic/claude-haiku-4.5" };
  const reflection = { name: "openai/gpt-5" };
  const extra = { name: "openai/gpt-5-mini" };
  const optimizer = {
    choice: "gepa" as const,
    taskModel: task,
    reflectionModel: reflection,
    extraReflectionModels: [extra],
  };
  assert.deepEqual(runModels(optimizer, false), [task, reflection]);
  assert.deepEqual(runModels({ ...optimizer, choice: "shinka_evolve" }, true), [
    task,
    reflection,
    extra,
    reflection,
  ]);
  assert.deepEqual(
    runModels({ ...optimizer, taskModel: { name: " " }, reflectionModel: null }, true),
    [],
  );
});

test("an older draft's subscription task model needs no call hold", () => {
  const reflection = { name: "openai/gpt-5" };
  const optimizer = {
    choice: "gepa" as const,
    taskModel: { name: "subscription:claude", subscription_cli: "claude" },
    reflectionModel: reflection,
    extraReflectionModels: [],
  };
  assert.deepEqual(runModels(optimizer, false), [reflection]);
});

test("the floor prices the literal model declared by the metric", () => {
  const optimizer = {
    choice: "gepa" as const,
    taskModel: null,
    reflectionModel: { name: "openai/cheap" },
    extraReflectionModels: [],
  };
  assert.equal(
    runModels(
      optimizer,
      true,
      "from openascent import llm\nllm('x', model='anthropic/expensive')",
    ).at(-1)?.name,
    "anthropic/expensive",
  );
});

test("the floor prices a stored metric model", () => {
  const optimizer = {
    choice: "gepa" as const,
    taskModel: null,
    reflectionModel: { name: "openai/r" },
    extraReflectionModels: [],
  };
  const stored = { name: "anthropic/old", token_source: "byok" as const };
  assert.deepEqual(runModels(optimizer, true, "llm()", stored).at(-1), stored);
  assert.deepEqual(runModels(optimizer, false, "pass", stored).at(-1), optimizer.reflectionModel);
});

test("a declared extra reflection model keeps its source for the floor", () => {
  const extra = {
    name: "anthropic/claude-x",
    token_source: "byok" as const,
    byok_provider: "anthropic",
  };
  const optimizer = {
    choice: "shinka_evolve" as const,
    taskModel: null,
    reflectionModel: { name: "openai/gpt-4o-mini", token_source: "managed" as const },
    extraReflectionModels: [extra],
  };
  assert.deepEqual(
    runModels(optimizer, true, "from openascent import llm\nllm(model='anthropic/claude-x')").at(
      -1,
    ),
    extra,
  );
});

test("a stale extra reflection model does not set the source for other optimizers", () => {
  const optimizer = {
    choice: "gepa" as const,
    taskModel: null,
    reflectionModel: { name: "openai/gpt-4o-mini", token_source: "managed" as const },
    extraReflectionModels: [
      { name: "anthropic/claude-x", token_source: "byok" as const, byok_provider: "anthropic" },
    ],
  };
  assert.equal(
    runModels(optimizer, true, "from openascent import llm\nllm(model='anthropic/claude-x')").at(-1)
      ?.token_source,
    "managed",
  );
});

test("the declared model is marked unpriced when its hold is unknown", () => {
  assert.equal(runFloor({ boxHoldCents: 10, callHoldCents: [2, null] }).unpriced, true);
  assert.equal(runFloor({ boxHoldCents: 10, callHoldCents: [2, 5] }).unpriced, false);
});

test("metric model parsing ignores comments and reads aliases", () => {
  const optimizer = {
    choice: "gepa" as const,
    taskModel: null,
    reflectionModel: { name: "openai/cheap" },
    extraReflectionModels: [],
  };
  assert.equal(
    runModels(
      optimizer,
      true,
      "# llm(model='wrong')\nfrom openascent import llm as judge\njudge('x', model='anthropic/a')",
    ).at(-1)?.name,
    "anthropic/a",
  );
  assert.equal(
    runModels(optimizer, true, "from openascent import llm\nllm(model=choice)").at(-1)?.name,
    "openai/cheap",
  );
  assert.equal(
    runModels(
      optimizer,
      true,
      "import openascent\nopenascent . llm(model=(r'openai/' 'judge'))",
    ).at(-1)?.name,
    "openai/judge",
  );
  assert.equal(
    runModels(optimizer, true, "from openascent import llm\nllm(model='openai/\\x6audge')").at(-1)
      ?.name,
    "openai/judge",
  );
});

test("unsafe helper values and mixed None declarations fall back", () => {
  const optimizer = {
    choice: "gepa" as const,
    taskModel: null,
    reflectionModel: { name: "openai/reflection" },
    extraReflectionModels: [],
  };
  for (const code of [
    "from openascent import llm\nx = llm",
    "from openascent import llm\npartial(llm, model='other')",
    "from openascent import llm\nf(llm)",
    "import openascent\nx = openascent.llm",
    "from openascent import llm as judge\nx=judge",
  ]) {
    assert.equal(
      runModels(
        optimizer,
        true,
        `${code}\nfrom openascent import llm\nllm(model='openai/declared')`,
      ).at(-1)?.name,
      "openai/reflection",
    );
  }
  assert.equal(
    runModels(
      optimizer,
      true,
      "from openascent import llm\nllm(model=None); llm(model='openai/declared')",
    ).at(-1)?.name,
    "openai/reflection",
  );
  assert.equal(
    runModels(
      optimizer,
      true,
      "from openascent import llm\nllm(model=(None)); llm(model='openai/declared')",
    ).at(-1)?.name,
    "openai/reflection",
  );
});

test("unrelated llm names do not hide a declared helper model", () => {
  const optimizer = {
    choice: "gepa" as const,
    taskModel: null,
    reflectionModel: { name: "openai/reflection" },
    extraReflectionModels: [],
  };
  for (const code of ["output.llm", "output.llm(model=choice)"]) {
    assert.equal(
      runModels(
        optimizer,
        true,
        `${code}\nfrom openascent import llm as judge\njudge(model='openai/declared')`,
      ).at(-1)?.name,
      "openai/declared",
    );
  }
  for (const code of [
    "from openascent import *\nllm(model='openai/declared')",
    "import openascent as s\ns.llm(model='openai/declared')",
  ]) {
    assert.equal(runModels(optimizer, true, code).at(-1)?.name, "openai/declared");
  }
});

test("an unmatched metric model takes the reflection source, and a matched one is the role", () => {
  const optimizer = {
    choice: "gepa" as const,
    taskModel: null,
    reflectionModel: { name: "openai/reflection", token_source: "byok" as const },
    extraReflectionModels: [],
  };
  assert.deepEqual(
    runModels(optimizer, true, "from openascent import llm\nllm(model='openai/judge')").at(-1),
    { name: "openai/judge", token_source: "byok" },
  );
  const matched = { name: "openai/gpt-5", token_source: "byok" as const, byok_provider: "custom" };
  assert.equal(
    runModels(
      { ...optimizer, taskModel: matched },
      true,
      "from openascent import llm\nllm(model='openai/gpt-5')",
    ).at(-1),
    matched,
  );
});
