"use client";
/** The MCP servers in the CLIs' own configs that did not start in an engine chat, and the CLI's sign-in to one. */
import * as React from "react";
import { isLocalMode } from "@/shared/lib/runtime-env";
import type { McpFailure, McpSignInTarget } from "../types";
import { EngineError, engineCall } from "./client";

const POLL_MS = 2000;
// T3 and the CLIs do not say that the user gave up, so the wait needs an end.
const LONGEST_SIGN_IN_MS = 5 * 60_000;

const wait = (ms: number) => new Promise<void>((done) => setTimeout(done, ms));

/**
 * Opens the page of a server's sign-in and waits until the browser finished it.
 *
 * False: the wait ended first, or `wanted` said no. Throws when the CLI refuses.
 */
export async function signInToMcpServer(
  target: McpSignInTarget,
  wanted: () => boolean,
): Promise<boolean> {
  const { url } = await engineCall<{ url: string | null }>("mcp", "signIn", target);
  if (!url) return true;
  if (!wanted()) return false;
  // The address comes from the server, so no other scheme may open.
  if (!/^https?:\/\//i.test(url)) throw new Error("not a web address");
  window.open(url, "_blank", "noopener,noreferrer");
  const ends = Date.now() + LONGEST_SIGN_IN_MS;
  do {
    await wait(POLL_MS);
    if (!wanted()) return false;
    try {
      if (await engineCall<boolean>("mcp", "signInFinished", target)) return true;
    } catch (error) {
      // The sign-in goes on in the engine when one answer does not come. It ends with the engine.
      if (!(error instanceof EngineError) || error.code !== "disconnected" || error.reason === "off" || error.reason === "failed") throw error;
    }
  } while (Date.now() < ends);
  return false;
}

export interface McpFailures {
  /** Null when the engine does not answer: it is off, or this is not a Mac. */
  failures: readonly McpFailure[] | null;
  /** The failure whose sign-in runs now. */
  signingIn: McpFailure | null;
  /** Opens the sign-in page and waits for its end. Throws when the CLI refuses. */
  signIn: (failure: McpFailure) => Promise<void>;
}

export function useMcpFailures(): McpFailures {
  const [failures, setFailures] = React.useState<readonly McpFailure[] | null>(null);
  const [signingIn, setSigningIn] = React.useState<McpFailure | null>(null);
  const mounted = React.useRef(false);

  const load = React.useCallback(async () => {
    const next = await engineCall<readonly McpFailure[]>("mcp", "failures").catch(() => null);
    if (mounted.current) setFailures(next);
  }, []);

  React.useEffect(() => {
    mounted.current = true;
    if (isLocalMode()) void load();
    return () => {
      mounted.current = false;
    };
  }, [load]);

  const signIn = React.useCallback(
    async (failure: McpFailure) => {
      const target = failure.signIn;
      if (!target) return;
      setSigningIn(failure);
      try {
        await signInToMcpServer(target, () => mounted.current);
        if (mounted.current) await load();
      } finally {
        if (mounted.current) setSigningIn(null);
      }
    },
    [load],
  );

  return { failures, signingIn, signIn };
}
