"use client";

import * as React from "react";
import { signIn, useSession } from "next-auth/react";

import { ApiError, authorizeDesktopLink, setApiAuthToken } from "@/shared/lib/api";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { AppMark } from "@/shared/ui/app-mark";
import { CircleNotch } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import {
  appSignInParams,
  appSignInProvider,
  appSignInReturnPath,
  approvedCallbackUrl,
  errorMessageKey,
  parseLinkRequest,
} from "../lib/consent";

type LinkError = { key: string; params?: Record<string, string | number> };

/**
 * Hand-off page of the Mac app's browser sign-in. The route is login-gated, so
 * the user is signed in here. The page asks the backend for a single-use code
 * at once and hands it to the Mac app's skynet:// URL; it shows a screen only
 * while it returns to the Mac app, or when the request fails. A request from
 * the Google or GitHub button first runs that provider's sign-in.
 */
export function DesktopLinkConsent({ query }: { query: string }) {
  const { data: session } = useSession();
  const parsed = React.useMemo(() => parseLinkRequest(new URLSearchParams(query)), [query]);
  const [error, setError] = React.useState<LinkError | null>(null);
  const started = React.useRef(false);
  const token = session?.backendAccessToken;
  const provider = React.useMemo(() => appSignInProvider(new URLSearchParams(query)), [query]);

  React.useEffect(() => {
    if (!parsed.ok || !token || started.current) return;
    started.current = true;
    // The Mac app's Google or GitHub button always runs that sign-in, also in a
    // browser that is signed in already, so the user picks the account.
    if (provider) {
      void signIn(provider, { callbackUrl: appSignInReturnPath(`/desktop/link?${query}`) }, appSignInParams(provider));
      return;
    }
    const request = parsed.request;
    // Effects run child-before-parent, so the root token bridge may not have set the bearer yet.
    setApiAuthToken(token);
    authorizeDesktopLink({
      redirect_uri: request.redirectUri,
      code_challenge: request.codeChallenge,
      code_challenge_method: "S256",
      scope: request.scopes.join(" "),
      device_name: request.deviceName,
      image: session?.user?.image ?? undefined,
    })
      .then(({ code }) => {
        const url = approvedCallbackUrl(request, code);
        if (url) window.location.assign(url);
        else setError({ key: "desktop_link.error.invalid_redirect" });
      })
      .catch((err: unknown) => {
        const apiError = err instanceof ApiError ? err : undefined;
        const limit = apiError?.params?.limit;
        setError({
          key: errorMessageKey(apiError?.code, apiError?.status),
          params: { limit: typeof limit === "number" ? limit : 10 },
        });
      });
  }, [parsed, token, session?.user?.image, provider, query]);

  const problem = !parsed.ok ? { key: errorMessageKey(parsed.problem) } : error;
  return (
    <div className="flex min-h-dvh items-center justify-center px-4 py-10">
      <div className="flex w-full max-w-sm flex-col gap-5 rounded-2xl border border-border/50 bg-card p-6 text-card-foreground shadow-sm">
        <AppMark className="mx-auto size-12 text-foreground" aria-hidden />
        {problem ? (
          <>
            {/* The global h1 size (globals.css) is unlayered, so the heading forces its own with "!". */}
            <h1 className="text-center text-lg! leading-snug! font-semibold text-foreground">
              {msg("desktop_link.error_title")}
            </h1>
            <InlineErrorRow message={msg(problem.key as MessageKey, problem.params)} />
          </>
        ) : (
          <p role="status" className="flex items-center justify-center gap-2 text-sm text-muted-foreground">
            <CircleNotch className="size-4 animate-spin" aria-hidden />
            {msg("desktop_link.returning")}
          </p>
        )}
      </div>
    </div>
  );
}
