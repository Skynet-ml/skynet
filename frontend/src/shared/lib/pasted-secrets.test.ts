import assert from "node:assert/strict";
import { test } from "node:test";

import { isSecretName, secretFromInput, secretReference, takeSecrets } from "./pasted-secrets.ts";

// Made here, so that no text in the repository looks like a real key.
const github = "ghp_" + "aBC1".repeat(9);
const openrouter = "sk-or-v1-" + "0a".repeat(32);

void test("a key alone and a NAME=key line become secrets, and other lines stay", () => {
  assert.deepEqual(takeSecrets(github), {
    secrets: [{ name: "GITHUB_TOKEN", value: github, text: github }],
    rest: "",
  });
  const taken = takeSecrets(`use these\nexport ROUTER="${openrouter}" # mine\n${github}\nthanks`);
  assert.deepEqual(
    taken?.secrets.map(({ name, value }) => [name, value]),
    [
      ["ROUTER", openrouter],
      ["GITHUB_TOKEN", github],
    ],
  );
  assert.equal(taken?.rest, "use these\nthanks");
});

void test("a public variable, prose, a slug and an unknown format are left alone", () => {
  for (const text of [
    `VITE_KEY=${github}`,
    `my key is ${github}`,
    "ghp_" + "a".repeat(36),
    "NAME=value",
    "",
  ])
    assert.equal(takeSecrets(text), null, text);
});

void test("two keys never get the same name", () => {
  const names = takeSecrets(`${github}\n${github}`, ["GITHUB_TOKEN"])?.secrets.map((s) => s.name);
  assert.deepEqual(names, ["GITHUB_TOKEN_2", "GITHUB_TOKEN_3"]);
});

void test("a name must be a variable name and not a key", () => {
  assert.equal(isSecretName("MY_KEY"), true);
  assert.equal(isSecretName("my key"), false);
  assert.equal(isSecretName(github), false);
});

void test("the message holds the name and the path only", () => {
  assert.equal(
    secretReference("K", "/state/secrets/files/ab"),
    "K (saved in `/state/secrets/files/ab`; read it inside commands and never print it)",
  );
});

void test("a typed secret can be any text, and NAME=value also gives the name", () => {
  assert.equal(secretFromInput("  any words ").value, "any words");
  const { name, value } = secretFromInput("DB_PASS=hush");
  assert.deepEqual([name, value], ["DB_PASS", "hush"]);
});
