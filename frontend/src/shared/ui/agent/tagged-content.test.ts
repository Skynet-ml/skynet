import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";

registerHooks({
  resolve(specifier, context, nextResolve) {
    const base = specifier.startsWith("@/")
      ? new URL(`../../../${specifier.slice(2)}`, import.meta.url)
      : specifier.startsWith("./") && context.parentURL?.includes("/shared/")
        ? new URL(specifier, context.parentURL)
        : null;
    if (base && !/\.[a-z]+$/.test(base.pathname))
      return { shortCircuit: true, url: `${base.href}.ts` };
    return nextResolve(specifier, context);
  },
});

const { contentPins, contentTags, editedTags, sentPins, taggedContent, unclearEditedTag, unclearTag } = await import("./tagged-content.ts");
const { pickPins, withPins } = await import("./model-tags.ts");
const { joinLineComments } = await import("./line-comments.ts");
const { joinPastes } = await import("./pasted-text.ts");

const GPT = { value: "codex-cli/gpt", name: "GPT-6", label: "GPT-6 · Codex" };
const TAG = { value: GPT.value, label: GPT.label };
const comments = [{ path: "src/a.ts", line: 3, text: "ask @GPT-6" }];
const paste = "a pasted @GPT-6\n".repeat(80);
const whole = (text: string) =>
  joinLineComments(joinPastes({ text, pastes: [paste], files: [] }), comments);

test("only the typed text tags a model, not a paste or a line comment", () => {
  assert.deepEqual(contentTags(whole("hi"), [GPT]), []);
  assert.deepEqual(contentTags(whole("hi @GPT-6"), [GPT]), [TAG]);
});

test("a model whose CLI is signed out is not tagged", () => {
  assert.deepEqual(contentTags("@GPT-6", [{ ...GPT, signedOut: true }]), []);
});

test("an edit reads the tags from its text, and a plain resend keeps the stored ones", () => {
  const sent = { content: "ask GPT-6", modelTags: [TAG] };
  assert.deepEqual(editedTags(sent, "ask GPT-6 "), [TAG]);
  assert.deepEqual(editedTags(sent, "ask nobody", [GPT]), []);
  assert.deepEqual(editedTags(sent, "now ask @GPT-6"), [TAG], "the model left the list");
  assert.deepEqual(editedTags(undefined, "ask @GPT-6", [GPT]), [TAG]);
});

const CLAUDE = { value: "claude/opus", name: "Opus", label: "Opus · Claude", efforts: ["low", "high"] };
const PAID = { ...CLAUDE, value: "vendor/opus", label: "Opus · Credits" };
const claude = (effort?: string) => ({ value: CLAUDE.value, label: CLAUDE.label, ...(effort ? { effort } : {}) });

test("a draft's tag keeps its host when the list changes", () => {
  const draft = "ask @Opus\u00a0High";
  const pins = contentPins(draft, [CLAUDE]);
  assert.deepEqual(pins, { Opus: CLAUDE.value });
  assert.deepEqual(contentTags(draft, [PAID, CLAUDE], pins), [claude("high")]);
  assert.deepEqual(contentTags(draft, [PAID], pins), []);
  assert.equal(unclearTag(draft, [PAID], pins), "@Opus\u00a0High");
  // The pin stays while the model is away, and while a cut takes the tag out of the text.
  assert.deepEqual(contentPins(`${draft} now`, [PAID], pins), pins);
  assert.deepEqual(contentPins("ask", [PAID], pins), pins);
});

test("an edit keeps the host and both efforts, in another language too", () => {
  const sent = {
    content: "@Opus\u00a0נמוכה or @Opus\u00a0גבוהה",
    modelTags: [claude("low"), claude("high")],
  };
  assert.deepEqual(sentPins(sent), { Opus: CLAUDE.value });
  assert.deepEqual(editedTags(sent, `${sent.content}?`, [PAID, CLAUDE]), sent.modelTags);
  assert.equal(unclearEditedTag(sent, `${sent.content}?`, [PAID, CLAUDE]), null);
});

test("an edit whose model or effort is not available names the tag and sends no other", () => {
  const sent = { content: "@Opus\u00a0High", modelTags: [claude("high")] };
  assert.deepEqual(editedTags(sent, "@Opus\u00a0High go", [PAID]), []);
  assert.equal(unclearEditedTag(sent, "@Opus\u00a0High go", [PAID]), "@Opus\u00a0High");
  assert.equal(unclearEditedTag(sent, "@Opus\u00a0Medium", [CLAUDE]), "@Opus\u00a0Medium");
  assert.equal(unclearEditedTag(sent, "@Opus\u00a0Lo", [CLAUDE]), "@Opus\u00a0Lo");
  assert.equal(unclearEditedTag(sent, sent.content, [PAID]), null, "a plain resend keeps its tags");
});

test("an old message gets its tags in the typed text and keeps its paste and comments", () => {
  assert.equal(taggedContent(whole("ask GPT-6"), [TAG]), whole("ask @GPT-6"));
  assert.equal(taggedContent(whole("ask @GPT-6"), [TAG]), whole("ask @GPT-6"));
  assert.equal(taggedContent("ask GPT-6", undefined), "ask GPT-6");
});

const HIGH = "@Opus\u00a0High";
type Draft = { text: string; pins: Record<string, string> };
type Models = Parameters<typeof contentTags>[1];
// One render of a composer: its pins follow its text and the present list.
const show = (draft: Draft, text: string, models: Models): Draft => ({
  text,
  pins: contentPins(text, models, draft.pins),
});
const EMPTY: Draft = { text: "", pins: {} };
const sentMessage = { content: HIGH, modelTags: [claude("high")] };
const CREATE: Record<string, () => Draft> = {
  type: () => show(EMPTY, HIGH, [CLAUDE]),
  "menu pick": () =>
    show({ text: "", pins: pickPins({}, HIGH, CLAUDE) }, HIGH, [CLAUDE]),
  "sent message": () => ({ text: HIGH, pins: sentPins(sentMessage) }),
};
const MOVE: Record<string, (draft: Draft, models: Models) => Draft> = {
  type: (d, models) => show(d, `${d.text} now`, models),
  paste: (d, models) => show(d, `${d.text} or ${d.text}`, models),
  "cut and paste": (d, models) => show(show(d, "", models), `see ${d.text}`, models),
  "delete and undo": (d, models) => show(show(d, "see", models), d.text, models),
  "draft restore": (d, models) => show(JSON.parse(JSON.stringify(d)), d.text, models),
};
const HOSTS: Record<string, Models> = { one: [CLAUDE], several: [PAID, CLAUDE], gone: [PAID] };

test("a tag keeps its host, or is unclear, however it was made and moved", () => {
  for (const [made, create] of Object.entries(CREATE))
    for (const [host, models] of Object.entries(HOSTS)) {
      const gone = host === "gone";
      const want = gone ? [] : [claude("high")];
      const stop = gone ? HIGH : null;
      for (const [moved, move] of Object.entries(MOVE)) {
        const name = `${made}, ${moved}, ${host}`;
        const { text, pins } = move(create(), models);
        assert.deepEqual(contentTags(text, models, pins), want, name);
        assert.equal(unclearTag(text, models, pins), stop, name);
      }
      const { text, pins } = create();
      const sent = { content: text, modelTags: contentTags(text, [CLAUDE], pins) };
      const edit = `${text} now`;
      assert.deepEqual(editedTags(sent, edit, models), want, `${made}, edit, ${host}`);
      assert.equal(unclearEditedTag(sent, edit, models), stop, `${made}, edit, ${host}`);
      // The server checks a stored tag again, so a plain resend keeps it.
      assert.deepEqual(editedTags(sent, text, models), [claude("high")], `${made}, resend, ${host}`);
    }
});

test("a new pick gives every copy of the name its new host", () => {
  const pins = pickPins({ Opus: CLAUDE.value }, "@Opus", PAID);
  const text = "@Opus and @Opus\u00a0High";
  assert.equal(unclearTag(text, [PAID], pins), null);
  assert.deepEqual(
    contentTags(text, [PAID], pins).map((tag) => tag.value),
    [PAID.value, PAID.value],
  );
  // In an edit too, where the text can be the same as the sent one.
  const sent = { content: "@Opus", modelTags: [claude()] };
  assert.equal(editedTags(sent, "@Opus", [PAID], pins)[0]?.value, PAID.value);
});

test("the questions and options that a model wrote tag nothing", () => {
  // The text of `answersMessage` in ask-user.ts.
  const answers =
    `User has answered your questions: "Ask @Opus or @GPT-6?"="@Opus". ` +
    "You can now continue with the user's answers in mind.";
  const list = [CLAUDE, GPT];
  assert.deepEqual(contentTags(answers, list), []);
  assert.deepEqual(contentPins(answers, list), {});
  assert.deepEqual(editedTags({ content: answers }, answers.replace("or", "and"), list), []);
  // One of the two sentences can go in an edit.
  assert.deepEqual(contentTags(answers.slice(0, -5), list), []);
  assert.deepEqual(contentTags(answers.slice(10), list), []);
  assert.deepEqual(contentTags(`${answers}\n\n@GPT-6 too`, list), [TAG], "the user's own text tags");
  assert.equal(unclearTag(answers, [PAID, CLAUDE]), null);
  const stored = taggedContent(`${answers}\n\nGPT-6 too`, [TAG]);
  assert.equal(stored, `${answers}\n\n@GPT-6 too`);
  assert.deepEqual(contentTags(answers, withPins(list, { Opus: CLAUDE.value })), []);
});

test("the text for a tag that cannot be sent names no menu, in every language", () => {
  const dir = new URL("../../../../../i18n/locales/ui/", import.meta.url);
  const texts = readdirSync(dir).flatMap((file) => {
    if (!file.endsWith(".json")) return [];
    const catalog = JSON.parse(readFileSync(new URL(file, dir), "utf8"));
    return "agent.model_tags.unclear" in catalog ? [catalog["agent.model_tags.unclear"]] : [];
  });
  assert.equal(texts.length, 17);
  for (const text of texts) {
    assert.ok(text.includes("{tag}"), text);
    assert.doesNotMatch(text, /@/, text);
  }
});
