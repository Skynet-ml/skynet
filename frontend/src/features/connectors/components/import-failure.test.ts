import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const stubs: Record<string, string> = {
  "@/shared/lib/api":
    "export class ApiError extends Error {" +
    "  constructor(message, opts) { super(message); this.code = opts.code; }" +
    "}" +
    "export const isStorageQuotaError = (err) => err instanceof ApiError && err.code === 'quota';",
  "@/shared/lib/user-error":
    "export const userErrorMessage = (err, fallback) => err?.message || fallback;",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return {
        shortCircuit: true,
        url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}`,
      };
    }
    return nextResolve(specifier, context);
  },
});

const { ApiError } = (await import("@/shared/lib/api")) as unknown as {
  ApiError: new (message: string, opts: { code?: string }) => Error;
};
const { importFailure, RECONNECT_CODES } = await import("./import-failure.ts");

test("a storage-quota error gives no failure, because its own notice shows it", () => {
  assert.equal(importFailure(new ApiError("full", { code: "quota" }), "fallback"), null);
});

test("only a reconnect code asks for a new link", () => {
  for (const code of RECONNECT_CODES) {
    assert.deepEqual(importFailure(new ApiError("expired", { code }), "fallback"), {
      message: "expired",
      reconnect: true,
    });
  }
  assert.deepEqual(importFailure(new ApiError("bad file", { code: "connectors.bad_file" }), "f"), {
    message: "bad file",
    reconnect: false,
  });
});

test("an error with no code or no message gives a plain failure", () => {
  assert.deepEqual(importFailure(new ApiError("oops", {}), "fallback"), {
    message: "oops",
    reconnect: false,
  });
  assert.deepEqual(importFailure(null, "fallback"), { message: "fallback", reconnect: false });
});
