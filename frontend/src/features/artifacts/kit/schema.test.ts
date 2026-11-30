import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { describe, it } from "node:test";

// @ts-expect-error TS5097: node's test runner needs the .ts extension.
import { defaultLabelingView } from "./default-labeling-view.ts";
// @ts-expect-error TS5097: node's test runner needs the .ts extension.
import { coerce, hasValue, parseComponentView, readSuggestion } from "./schema.ts";

const parse = (value: unknown) => parseComponentView(JSON.stringify(value));
const LABEL = { type: "label_controls", controls: [{ column: "label", control: "single", options: ["a", "b"] }] };

void describe("parseComponentView", () => {
  void it("accepts the default labeling view and fills in its defaults", () => {
    const view = defaultLabelingView({
      labels: ["spam", "ham"],
      reasonColumn: "label_reason",
      confidenceColumn: "label_confidence",
      model: "gpt-4o-mini",
    });
    const parsed = parse(view);
    assert.ok(parsed.ok);
    assert.equal(parsed.view.label_column, "label");
    assert.deepEqual(
      parsed.view.controls.map((c: { column: string }) => c.column),
      ["label", "label_reason", "label_confidence"],
    );
    const judge = parsed.view.children.find((n: { type: string }) => n.type === "judge");
    assert.equal(judge?.sample_size, 20);
  });

  void it("the default view without a model has no AI help and no judge", () => {
    const parsed = parse(defaultLabelingView({ labels: ["x"] }));
    assert.ok(parsed.ok);
    assert.deepEqual(
      parsed.view.children.map((n: { type: string }) => n.type),
      ["filter_bar", "progress", "row_viewer", "label_controls"],
    );
  });

  void it("names an unknown component and its path", () => {
    const parsed = parse({ children: [LABEL, { type: "group", children: [{ type: "chart" }] }] });
    assert.deepEqual(parsed, {
      ok: false,
      error: { code: "unknown_component", path: "$.children[1].children[0].type", name: "chart" },
    });
  });

  void it("names an unknown prop", () => {
    const parsed = parse({ children: [{ ...LABEL, color: "red" }] });
    assert.deepEqual(parsed, { ok: false, error: { code: "unknown_prop", path: "$.children[0]", name: "color" } });
  });

  void it("rejects bad props with their path", () => {
    const cases: Array<[unknown, string, string]> = [
      ["{", "json", "$"],
      [[], "not_object", "$"],
      [{ version: 2, children: [LABEL] }, "version", "$.version"],
      [{ children: [] }, "bad_prop", "$.children"],
      [{ children: [{ type: "label_controls", controls: [{ column: "l", control: "single" }] }] }, "missing_prop", "$.children[0].controls[0]"],
      [{ children: [{ type: "label_controls", controls: [{ column: "l", control: "single", options: ["a", "a"] }] }] }, "bad_prop", "$.children[0].controls[0].options[1]"],
      [{ children: [{ type: "label_controls", controls: [{ column: "l", control: "rating" }] }] }, "bad_prop", "$.children[0].controls[0].control"],
      [{ children: [{ type: "label_controls", controls: [{ column: "l", control: "text", min: 1 }] }] }, "unknown_prop", "$.children[0].controls[0]"],
      [{ children: [{ type: "label_controls", controls: [{ column: "l", control: "number", min: 2, max: 1 }] }] }, "bad_prop", "$.children[0].controls[0].max"],
      [{ children: [LABEL, { type: "data_table", page_size: 0 }] }, "bad_prop", "$.children[1].page_size"],
      [{ children: [LABEL, { type: "judge", model: "m", sample_size: 1.5 }] }, "bad_prop", "$.children[1].sample_size"],
      [{ children: [LABEL, { type: "ai_help" }] }, "missing_prop", "$.children[1]"],
      [{ children: [LABEL, LABEL] }, "duplicate_column", "$.children[1].controls[0].column"],
      [{ children: [{ type: "progress" }] }, "no_controls", "$.children"],
      [{ label_column: "other", children: [LABEL] }, "bad_prop", "$.label_column"],
      [{ children: [LABEL, { type: "row_viewer", fields: [{ column: "t" }, { column: "t" }] }] }, "bad_prop", "$.children[1].fields[1].column"],
      [{ children: [{ type: "label_controls", controls: [{ column: "l", control: "single", options: Array.from({ length: 51 }, (_, i) => `o${i}`) }] }] }, "bad_prop", "$.children[0].controls[0].options"],
      [{ children: [{ type: "label_controls", controls: [{ column: "l", control: "single", options: Array.from({ length: 201 }, (_, i) => `o${i}`) }] }] }, "bad_prop", "$.children[0].controls[0].options"],
    ];
    for (const [value, code, at] of cases) {
      const parsed = typeof value === "string" ? parseComponentView(value) : parse(value);
      assert.equal(parsed.ok, false, JSON.stringify(value));
      if (!parsed.ok) {
        assert.equal(parsed.error.code, code, JSON.stringify(value));
        assert.equal(parsed.error.path, at, JSON.stringify(value));
      }
    }
  });

  void it("rejects a tree that is too deep or too large", () => {
    let deep: Record<string, unknown> = LABEL;
    for (let i = 0; i < 9; i++) deep = { type: "group", children: [deep] };
    const tooDeep = parse({ children: [deep] });
    assert.ok(!tooDeep.ok && tooDeep.error.code === "too_large");
    const bars = { type: "group", children: Array.from({ length: 150 }, () => ({ type: "filter_bar" })) };
    const wide = parse({ children: [LABEL, bars, bars] });
    assert.ok(!wide.ok && wide.error.code === "too_large");
  });

  void it("lets a view with no controls show rows only", () => {
    const parsed = parse({ title: "Rows", children: [{ type: "data_table", columns: ["text"] }] });
    assert.ok(parsed.ok);
    assert.equal(parsed.view.label_column, "");
    assert.equal(parsed.view.title, "Rows");
  });
});

void describe("values", () => {
  const single = { column: "label", control: "single", options: ["a", "b"] } as const;
  const multi = { column: "tags", control: "multi", options: ["x", "y", "z"] } as const;
  const number = { column: "c", control: "number", min: 0, max: 1 } as const;
  const yesNo = { column: "ok", control: "yes_no" } as const;

  void it("hasValue treats empty cells as not labeled", () => {
    for (const value of [undefined, null, "", "  ", []]) assert.equal(hasValue(value), false);
    for (const value of ["a", 0, false, ["x"]]) assert.equal(hasValue(value), true);
  });

  void it("coerce keeps only values the control can hold", () => {
    assert.equal(coerce("a", single), "a");
    assert.equal(coerce("c", single), undefined);
    assert.deepEqual(coerce(["z", "x"], multi), ["x", "z"]);
    assert.equal(coerce(["x", "w"], multi), undefined);
    // A multi cell saved as one value or as JSON text reads as a list, as the controls show it.
    assert.deepEqual(coerce("y", multi), ["y"]);
    assert.deepEqual(coerce('["z", "x"]', multi), ["x", "z"]);
    assert.equal(coerce("[x", multi), undefined);
    assert.equal(coerce("0.5", number), 0.5);
    assert.equal(coerce(2, number), undefined);
    assert.equal(coerce("yes", yesNo), true);
    assert.equal(coerce("maybe", yesNo), undefined);
  });

  void it("readSuggestion reads the JSON object in a model answer and drops bad values", () => {
    const text = 'Sure: {"label": "b", "c": 3, "tags": ["y"], "other": 1} done';
    assert.deepEqual(readSuggestion(text, [single, number, multi]), { label: "b", tags: ["y"] });
    assert.deepEqual(readSuggestion("no json here", [single]), {});
    assert.deepEqual(readSuggestion("{not json}", [single]), {});
  });
});

const frontend = path.resolve(path.dirname(new URL(import.meta.url).pathname), "../../../..");

// node --test only loads .ts, so the kit's .tsx render tests run in a jiti child.
void it("component view render tests pass", () => {
  const result = spawnSync(
    path.join(frontend, "node_modules/.bin/jiti"),
    ["src/features/artifacts/kit/component-view.test.tsx"],
    {
      cwd: frontend,
      encoding: "utf8",
      // A jsdom child can hang on a failed assert; a timeout makes it fail instead.
      timeout: 120_000,
      env: {
        ...process.env,
        JITI_JSX: "1",
        JITI_ALIAS: JSON.stringify({ "@/": `${path.join(frontend, "src")}/` }),
      },
    },
  );
  assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`);
});
