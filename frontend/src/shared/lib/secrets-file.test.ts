import { test } from "node:test";
import assert from "node:assert/strict";
import { chmodSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pickBackendAuthSecret, readSecretsFile } from "./secrets-file.ts";

function secretsFile(content: string): string {
  const file = join(mkdtempSync(join(tmpdir(), "secrets-file-")), "stack-secrets.json");
  writeFileSync(file, content, { mode: 0o600 });
  return file;
}

test("the file's BACKEND_AUTH_SECRET beats the env", () => {
  const file = readSecretsFile(secretsFile(JSON.stringify({ BACKEND_AUTH_SECRET: "file", AUTH_SECRET: "file-auth" })));
  assert.equal(pickBackendAuthSecret(file, { BACKEND_AUTH_SECRET: "env", AUTH_SECRET: "env-auth" }), "file");
});

test("the env BACKEND_AUTH_SECRET beats the file's AUTH_SECRET", () => {
  const file = readSecretsFile(secretsFile(JSON.stringify({ AUTH_SECRET: "file-auth" })));
  assert.equal(pickBackendAuthSecret(file, { BACKEND_AUTH_SECRET: "env", AUTH_SECRET: "env-auth" }), "env");
});

test("the env AUTH_SECRET is the last fallback", () => {
  assert.equal(pickBackendAuthSecret({}, { AUTH_SECRET: "env-auth" }), "env-auth");
  assert.equal(pickBackendAuthSecret({}, {}), undefined);
});

test("no file, a missing file and an unreadable file fall back to the env", () => {
  const unreadable = secretsFile(JSON.stringify({ BACKEND_AUTH_SECRET: "file" }));
  chmodSync(unreadable, 0o000);
  for (const path of [undefined, join(tmpdir(), "no-such-dir-sky-1182", "stack-secrets.json"), unreadable]) {
    const file = readSecretsFile(path);
    assert.deepEqual(file, {});
    assert.equal(pickBackendAuthSecret(file, { BACKEND_AUTH_SECRET: "env" }), "env");
  }
});

test("a damaged file or a bad entry does not throw", () => {
  for (const content of ["{not json", "[]", "null", '"text"']) {
    assert.deepEqual(readSecretsFile(secretsFile(content)), {});
  }
  const file = readSecretsFile(secretsFile(JSON.stringify({ BACKEND_AUTH_SECRET: 42, AUTH_SECRET: "file-auth" })));
  assert.deepEqual(file, { AUTH_SECRET: "file-auth" });
  assert.equal(pickBackendAuthSecret(file, {}), "file-auth");
});
