"use client";

import {
  SessionContext,
  SessionProvider as NextAuthSessionProvider,
  getSession,
  useSession,
} from "next-auth/react";
import type { ComponentProps } from "react";
import * as React from "react";
import { askSession } from "@/shared/lib/ask-session";
import { endSession } from "@/shared/lib/end-session";
import { setApiAuthAccount, setApiAuthToken, setApiAuthTokenRefresher } from "@/shared/lib/api";
import { completeInsecurePage } from "@/shared/lib/insecure-page";
import { sessionIdentity } from "@/shared/lib/session-identity";
import { ACCOUNT_MISSING_EVENT, signOutOnce } from "@/shared/lib/account-missing";

// Before the first render, because components make ids while they render.
if (typeof window !== "undefined") completeInsecurePage();

type SessionProviderProps = ComponentProps<typeof NextAuthSessionProvider>;

export function SessionProvider(props: SessionProviderProps) {
  // Refetch every 5 min to keep ``backendAccessToken`` fresh; the backend
  // bearer JWT has a 15-min TTL (BACKEND_AUTH_TOKEN_TTL_SECONDS=900) and
  // without polling the in-memory token expires while the modal sits open.
  return (
    <NextAuthSessionProvider
      refetchInterval={300}
      refetchOnWindowFocus={false}
      refetchWhenOffline={false}
      {...props}
    >
      <KeepSession>
        <ApiAuthTokenBridge />
        {props.children}
      </KeepSession>
    </NextAuthSessionProvider>
  );
}

/**
 * Keep the last session until the server itself says "signed out".
 *
 * NextAuth reports every failed check (network, sleep, slow server) as signed
 * out. The app would then close and lose the text that the user typed.
 */
function KeepSession({ children }: { children: React.ReactNode }) {
  const value = React.useContext(SessionContext);
  const live = value?.data ?? null;
  const [kept, setKept] = React.useState(live);
  if (live && live !== kept) setKept(live);
  const unsure = !live && kept !== null;
  React.useEffect(() => {
    if (!unsure) return;
    return askSession(() => {
      setKept(null);
      return true;
    });
  }, [unsure]);
  const data = live ?? kept;
  const shown = React.useMemo(
    // NextAuth also says "loading" during an update of a session that it has.
    () => (value && data ? { ...value, data, status: "authenticated" as const } : value),
    [value, data],
  );
  return <SessionContext.Provider value={shown}>{children}</SessionContext.Provider>;
}

function ApiAuthTokenBridge() {
  const { data: session } = useSession();
  const account = sessionIdentity(session);

  React.useEffect(() => {
    setApiAuthToken(session?.backendAccessToken);
    setApiAuthAccount(account);
  }, [session?.backendAccessToken, account]);

  // On a 401 the API layer calls this to mint a fresh bearer by re-fetching
  // the session — recovers a tab whose cached token expired while idle
  // during a long run, without forcing a full reload.
  React.useEffect(() => {
    if (!session?.backendAccessToken) {
      setApiAuthTokenRefresher(undefined);
      return;
    }
    setApiAuthTokenRefresher(async () => {
      const fresh = await getSession();
      // Another window can sign in as another user; this page still acts for the first one.
      return sessionIdentity(fresh) === account ? fresh?.backendAccessToken : undefined;
    });
    return () => setApiAuthTokenRefresher(undefined);
  }, [session?.backendAccessToken, account]);

  // The backend says this browser's account no longer exists (deleted, or
  // never provisioned). No token refresh can fix that, so end the session and
  // send the user to sign in rather than leaving every request failing.
  React.useEffect(() => {
    const onAccountMissing = signOutOnce(() => endSession("/login"));
    window.addEventListener(ACCOUNT_MISSING_EVENT, onAccountMissing);
    return () => window.removeEventListener(ACCOUNT_MISSING_EVENT, onAccountMissing);
  }, []);

  return null;
}
