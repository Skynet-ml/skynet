"use client";

import * as React from "react";
import { signIn, useSession } from "next-auth/react";

import { ApiError, authorizeDesktopLink, setApiAuthToken } from "@/shared/lib/api";
import { useWait } from "@/shared/hooks/use-wait";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { AppMark } from "@/shared/ui/app-mark";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import {
  appSignInParams,
  appSignInProvider,
  appSignInReturnPath,
  approvedCallbackUrl,
  errorMessageKey,
  needsApproval,
  parseLinkRequest,
} from "../lib/consent";
import { ArrowSquareOut } from "@/shared/ui/icons";
import { Bone } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";

type LinkError = { key: string };

/**
 * Hand-off page of the Mac app's browser sign-in. The route is login-gated, so
 * the user is signed in here. The page asks the backend for a single-use code
 * and hands it to the Mac app's URL at once, with no confirm step
 * (SKY-1223). Only a request for phone control waits for "Allow" (SKY-1736).
 * Only the Mac app can use the code: it goes only to the fixed
 * skynet:// or skynet-staging:// callback, and the Mac redeems it only with a state that its own
 * vault key encrypted and its PKCE verifier. A request from an older Mac app's
 * Google or GitHub button first runs that provider's sign-in here; current
 * builds start it on /api/auth/desktop-link.
 */
export function DesktopLinkConsent({ query }: { query: string }) {
  const { data: session } = useSession();
  const parsed = React.useMemo(() => parseLinkRequest(new URLSearchParams(query)), [query]);
  const [error, setError] = React.useState<LinkError | null>(null);
  const started = React.useRef(false);
  const [allowed, setAllowed] = React.useState(false);
  const [returned, setReturned] = React.useState(false);
  const asks = parsed.ok && needsApproval(parsed.request) && !allowed;
  const token = session?.backendAccessToken;
  const image = session?.user?.image ?? undefined;

  React.useEffect(() => {
    if (!parsed.ok || !token || started.current) return;
    const provider = appSignInProvider(new URLSearchParams(query));
    if (provider) {
      started.current = true;
      void signIn(provider, { callbackUrl: appSignInReturnPath(`/desktop/link?${query}`) }, appSignInParams(provider));
      return;
    }
    if (asks) return;
    started.current = true;
    const request = parsed.request;
    // Effects run child-before-parent, so the root token bridge may not have set the bearer yet.
    setApiAuthToken(token);
    authorizeDesktopLink({
      redirect_uri: request.redirectUri,
      code_challenge: request.codeChallenge,
      code_challenge_method: "S256",
      scope: request.scopes.join(" "),
      device_name: request.deviceName,
      device_hash: request.deviceHash,
      image,
    })
      .then(({ code }) => {
        const url = approvedCallbackUrl(request, code);
        if (!url) {
          setError({ key: "desktop_link.error.invalid_redirect" });
          return;
        }
        // The page stays open after the Mac app takes the code.
        setReturned(true);
        window.location.assign(url);
      })
      .catch((err: unknown) => {
        const apiError = err instanceof ApiError ? err : undefined;
        setError({ key: errorMessageKey(apiError?.code, apiError?.status) });
      });
  }, [parsed, token, query, image, asks]);

  const problem = !parsed.ok ? { key: errorMessageKey(parsed.problem) } : error;
  const wait = useWait({
    key: "desktop-link",
    active: !problem && !asks && !returned,
    failed: problem !== null,
  });
  return (
    <div className="flex min-h-dvh items-center justify-center px-4 py-10">
      <div className="flex w-full max-w-sm flex-col gap-5 animate-in fade-in-0 zoom-in-95 rounded-2xl border border-border/50 bg-card p-6 text-card-foreground shadow-sm duration-200 ease-out motion-reduce:animate-none">
        <AppMark className="mx-auto size-12 text-foreground" aria-hidden />
        {problem ? (
          <>
            {/* The global h1 size (globals.css) is unlayered, so the heading forces its own with "!". */}
            <h1 className="text-center text-lg! leading-snug! font-semibold text-foreground">
              {msg("desktop_link.error_title")}
            </h1>
            <InlineErrorRow message={msg(problem.key as MessageKey)} />
          </>
        ) : asks ? (
          <>
            <h1 className="text-center text-lg! leading-snug! font-semibold text-foreground">
              {msg("desktop_link.remote.title")}
            </h1>
            <p className="text-sm text-muted-foreground">
              {formatMsg("desktop_link.remote.body", { device: parsed.ok ? parsed.request.deviceName : "" })}
            </p>
            {/* The phone must use this account too, and the browser can be signed in to another one. */}
            {session?.user?.email && (
              <p dir="ltr" className="text-center text-sm font-medium break-all text-foreground">
                {session.user.email}
              </p>
            )}
            <Button disabled={!token} onClick={() => setAllowed(true)}>
              {msg("desktop_link.remote.allow")}
            </Button>
          </>
        ) : (
          <>
            <p role="status" className="flex items-center justify-center gap-2 text-sm text-muted-foreground">
              {/* The page cannot see the Mac app open, so nothing loads after the hand-off. */}
              {returned ? (
                <ArrowSquareOut className="size-4" aria-hidden />
              ) : (
                !wait && <Bone className="size-4" />
              )}
              {msg("desktop_link.returning")}
            </p>
            <WaitProgress wait={wait} label={msg("desktop_link.returning")} />
          </>
        )}
      </div>
    </div>
  );
}
