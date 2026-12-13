import assert from "node:assert/strict";
import { test } from "node:test";
import { accountDeletionConfirmed } from "./account-delete-confirmation.ts";

test("account deletion requires the exact typed confirmation", () => {
  for (const confirmation of ["", "delete", "DELET", "DELETE ", "person@example.test"]) {
    assert.equal(accountDeletionConfirmed(confirmation), false);
  }
  assert.equal(accountDeletionConfirmed("DELETE"), true);
});
