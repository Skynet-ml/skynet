import { after, before, mock, test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pickBackendAuthSecret, readSecretsFile } from "./secrets-file.ts";

// Every file and folder of these tests is under root, and after() removes it: some files hold probe strings.
let root: string;

before(() => {
  root = mkdtempSync(join(tmpdir(), "secrets-file-"));
});

after(() => {
  rmSync(root, { recursive: true, force: true });
});

function secretsFile(content: string): string {
  const file = join(mkdtempSync(join(root, "file-")), "stack-secrets.json");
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
  // A folder, not a 0000 file: CI runs as root, and root reads a 0000 file.
  const unreadable = mkdtempSync(join(root, "dir-"));
  for (const path of [undefined, join(root, "no-such-dir", "stack-secrets.json"), unreadable]) {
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

test("a damaged file logs no part of a secret", () => {
  const secret = "abcdefsecretvalue0123456789";
  const logged = mock.method(console, "error", () => {});
  try {
    assert.deepEqual(readSecretsFile(secretsFile(`{"AUTH_SECRET": ${secret}}`)), {});
    assert.deepEqual(readSecretsFile(secretsFile(`{"AUTH_SECRET": "${secret}" ${secret}}`)), {});
    assert.equal(logged.mock.callCount(), 2);
    for (const call of logged.mock.calls) {
      const text = call.arguments.map(String).join(" ");
      assert.match(text, /invalid JSON/);
      assert.ok(!text.includes(secret.slice(0, 6)), text);
    }
  } finally {
    logged.mock.restore();
  }
});

test("a missing or unreadable file logs only its errno code", () => {
  const logged = mock.method(console, "error", () => {});
  try {
    readSecretsFile(join(root, "no-such-dir", "stack-secrets.json"));
    readSecretsFile(mkdtempSync(join(root, "dir-")));
    assert.match(String(logged.mock.calls[0]?.arguments[0]), /cannot be read: ENOENT$/);
    assert.match(String(logged.mock.calls[1]?.arguments[0]), /cannot be read: EISDIR$/);
  } finally {
    logged.mock.restore();
  }
});
