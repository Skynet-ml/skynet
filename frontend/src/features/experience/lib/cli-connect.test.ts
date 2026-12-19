import { afterEach, test } from "node:test";
import assert from "node:assert/strict";

import {
  mayReadCliFolders,
  readCliConnectAnswer,
  shouldAskCliConnect,
  writeCliConnectAnswer,
  type CliConnectGate,
} from "./cli-connect.ts";

const ASK: CliConnectGate = {
  local: true,
  loaded: true,
  loadFailed: false,
  intakeOpen: false,
  answered: false,
  folders: ["not_installed", "signed_out", "not_installed"],
  running: false,
};

test("asks in the Mac app when no CLI is signed in and the user never answered", () => {
  assert.equal(shouldAskCliConnect(ASK), true);
});

test("an existing user whose setup is done is asked too", () => {
  // intake_completed true closes the setup; the question does not depend on it.
  assert.equal(shouldAskCliConnect({ ...ASK, intakeOpen: false, loaded: true }), true);
});

test("never asks outside the Mac app, before the setup state loads, when its read failed, or over the setup", () => {
  assert.equal(shouldAskCliConnect({ ...ASK, local: false }), false);
  assert.equal(shouldAskCliConnect({ ...ASK, loaded: false }), false);
  assert.equal(shouldAskCliConnect({ ...ASK, loadFailed: true }), false);
  assert.equal(shouldAskCliConnect({ ...ASK, intakeOpen: true }), false);
});

test("asks once: an answer in either direction ends it", () => {
  assert.equal(shouldAskCliConnect({ ...ASK, answered: true }), false);
});

test("never asks when a CLI is signed in, signing in, or a setup runs", () => {
  assert.equal(shouldAskCliConnect({ ...ASK, folders: ["signed_in", "signed_out", "not_installed"] }), false);
  assert.equal(shouldAskCliConnect({ ...ASK, folders: ["signing_in", "signed_out", "not_installed"] }), false);
  assert.equal(shouldAskCliConnect({ ...ASK, running: true }), false);
});

test("never asks while a folder read is out, or when one failed", () => {
  assert.equal(shouldAskCliConnect({ ...ASK, folders: [null, "signed_out", "not_installed"] }), false);
  assert.equal(shouldAskCliConnect({ ...ASK, folders: ["error", "signed_out", "not_installed"] }), false);
  assert.equal(shouldAskCliConnect({ ...ASK, folders: [] }), false);
});

test("the folders are read only when the question could show", () => {
  const { folders: _f, running: _r, ...gate } = ASK;
  assert.equal(mayReadCliFolders(gate), true);
  assert.equal(mayReadCliFolders({ ...gate, answered: true }), false);
  assert.equal(mayReadCliFolders({ ...gate, intakeOpen: true }), false);
  assert.equal(mayReadCliFolders({ ...gate, local: false }), false);
  assert.equal(mayReadCliFolders({ ...gate, loadFailed: true }), false);
});

const store = new Map<string, string>();
(globalThis as { window?: unknown }).window = {
  sessionStorage: {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => void store.set(key, value),
  },
};
afterEach(() => store.clear());

test("the answer is stored and read back; anything else reads as no answer", () => {
  assert.equal(readCliConnectAnswer(), null);
  writeCliConnectAnswer("remote");
  assert.equal(readCliConnectAnswer(), "remote");
  writeCliConnectAnswer("connect");
  assert.equal(readCliConnectAnswer(), "connect");
  store.set("app.cli-connect.answer", "maybe");
  assert.equal(readCliConnectAnswer(), null);
});
