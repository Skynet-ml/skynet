import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { canonicalProp, canonicalTag, UI_ELEMENTS } from "./ui-registry.ts";
import {
  ALIGN,
  BACKGROUND,
  BUTTON_SIZE,
  BUTTON_VARIANT,
  COLOR,
  JUSTIFY,
  LINE_COLOR,
  LIST_MARKER,
  LOADING_SIZE,
  RADIUS,
  SIZE,
  TEXT_ALIGN,
  WEIGHT,
} from "./ui-style.ts";

// The backend meta prompt teaches the ui block; these tests keep its lists equal to what
// the chat draws, so the model is never told a value or prop that the chat drops.
const PROMPT = readFileSync(
  join(import.meta.dirname, "../../../../../backend/core/service_gateway/agents/meta_prompt.py"),
  "utf8",
)
  .split(/\s+/)
  .join(" ");

/** A list as the prompt writes it: "a, b or c". */
function spoken(values: readonly string[]): string {
  return `${values.slice(0, -1).join(", ")} or ${values.at(-1)!}`;
}

/** The names that the prompt sentence starting with `lead` lists, without the (…) notes. */
function namesAfter(lead: string): string[] {
  const start = PROMPT.indexOf(lead);
  assert.notEqual(start, -1, lead);
  const rest = PROMPT.slice(start + lead.length).replace(/\([^)]*\)/g, "");
  return rest
    .slice(0, rest.indexOf("."))
    .split(/,| and /)
    .map((name) => name.trim())
    .filter(Boolean);
}

/** The props of `tag` in the registry, as a sorted list. */
function registryProps(tag: keyof typeof UI_ELEMENTS, skip: readonly string[] = []): string[] {
  return (UI_ELEMENTS[tag].props as readonly string[]).filter((p) => !skip.includes(p)).sort();
}

void describe("meta prompt and ui block tables", () => {
  void it("lists every value of each style table", () => {
    const keys = (table: Record<string, string>) => Object.keys(table);
    // In flex, justify stretch acts as start, so the prompt does not offer it.
    const justify = keys(JUSTIFY).filter((key) => key !== "stretch");
    // A divider with no color draws the default line, so the prompt names only the others.
    const line = keys(LINE_COLOR).filter((key) => key !== "default");
    for (const phrase of [
      `align (${spoken(keys(ALIGN))})`,
      `justify (${spoken(justify)})`,
      `Background is ${spoken(keys(BACKGROUND))}.`,
      `Radius is ${spoken(keys(RADIUS))}.`,
      `color (${spoken(keys(COLOR))})`,
      `size (${spoken(keys(SIZE))})`,
      `weight (${spoken(keys(WEIGHT))})`,
      `textAlign (${spoken(keys(TEXT_ALIGN))})`,
      `A divider takes color (${spoken(line)}).`,
      `A list takes marker (${spoken(LIST_MARKER)}).`,
      `A loading takes size (${spoken(LOADING_SIZE)}).`,
      // A button's color draws only danger, as the danger variant does.
      `A button takes variant (${spoken(keys(BUTTON_VARIANT))}), color (danger), size (${spoken(keys(BUTTON_SIZE))}),`,
    ])
      assert.ok(PROMPT.includes(phrase), phrase);
  });

  void it("gives card, grid and the text tags exactly their registry props", () => {
    assert.deepEqual(namesAfter("A card takes only ").sort(), registryProps("card"));
    assert.deepEqual(namesAfter("A grid takes only ").sort(), registryProps("grid"));
    const base = namesAfter("`<caption>` and `<label>` take ");
    const maxLines = namesAfter("`<title>`, `<text>` and `<caption>` also take ");
    const title = namesAfter("`<title>` also takes ");
    const text = namesAfter("`<text>` also takes ");
    assert.deepEqual([...base, ...maxLines, ...title].sort(), registryProps("title"));
    // tone is the first ui block version's color prop; old chats still use it.
    assert.deepEqual([...base, ...maxLines, ...text].sort(), registryProps("text", ["tone"]));
    assert.deepEqual([...base, ...maxLines].sort(), registryProps("caption"));
    assert.deepEqual([...base].sort(), registryProps("label"));
  });

  void it("gives the controls and the button their registry props", () => {
    // `copy` has its own sentence, and a button's label is its content.
    assert.deepEqual(
      namesAfter("A button takes ").sort(),
      registryProps("button", ["copy", "label"]),
    );
    const lead = "Each takes a label, ";
    const start = PROMPT.indexOf(lead);
    assert.notEqual(start, -1, lead);
    const sentence = PROMPT.slice(start, PROMPT.indexOf(".", start));
    const controls = [
      "input",
      "textarea",
      "checkbox",
      "select",
      "radio-group",
      "segmented-control",
      "slider",
      "date-picker",
    ] as const;
    const shared = registryProps("input").filter((prop) =>
      controls.every((tag) => (UI_ELEMENTS[tag].props as readonly string[]).includes(prop)),
    );
    assert.deepEqual(shared, ["defaultValue", "disabled", "label", "name", "value"]);
    // `name` only sets the field's HTML name; the form message uses the label.
    for (const prop of shared)
      if (prop !== "name") assert.match(sentence, new RegExp(`\\b${prop}\\b`), prop);
  });

  void it("names only registry props in each tag it shows", () => {
    const shown = [...PROMPT.matchAll(/`<([a-z-]+)((?: [A-Za-z]+)+) ?\/?>/g)];
    assert.ok(shown.length >= 10);
    for (const [, name, props] of shown) {
      const tag = canonicalTag(name!);
      assert.ok(tag, name);
      for (const prop of props!.trim().split(" "))
        assert.equal(canonicalProp(tag, prop), prop, `<${name!} ${prop}>`);
    }
  });
});
