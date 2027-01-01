/**
 * T3 reads the message `/logout` as a sign-out of the provider's account, and asks for `providers:manage`
 * (`sendsProviderSignOutPrompt` in its auth/RpcAuthorization.ts). Skynet talks to T3 with one full session, so for a
 * paired browser without that scope the check runs here, for every request on its way to T3.
 */
import { AsyncLocalStorage } from "node:async_hooks";
import { LocalChatError } from "./types.ts";

/** The backend sets it on each call for a browser that may not change accounts. */
export const NO_SIGN_OUT_HEADER = "x-skynet-no-sign-out";

const refused = new AsyncLocalStorage<true>();

/** Runs `work`, and all that it starts, without the right to sign an account out. */
export function withoutSignOut<T>(work: () => T): T {
  return refused.run(true, work);
}

/** Any text of the request counts, not only the fields known today. With files T3 reads the same text as an ordinary message. */
export function checkSignOut(input: unknown): void {
  if (refused.getStore() && holdsSignOut(input)) throw new LocalChatError("refused", "This browser may not sign an account out.", { reason: "sign_out" });
}

function holdsSignOut(value: unknown): boolean {
  // The same words as T3's `isProviderSignOutPrompt`: `trim()` also removes a byte order mark.
  if (typeof value === "string") return value.trim().toLowerCase() === "/logout";
  if (typeof value !== "object" || value === null) return false;
  const { attachments } = value as { readonly attachments?: unknown };
  const withFiles = Array.isArray(attachments) && attachments.length > 0;
  return Object.entries(value).some(([name, part]) => !(withFiles && name === "text") && holdsSignOut(part));
}
