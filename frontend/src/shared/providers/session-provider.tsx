"use client";

import {
  SessionProvider as NextAuthSessionProvider,
  getSession,
  signOut,
  useSession,
} from "next-auth/react";
import type { ComponentProps } from "react";
import * as React from "react";
import { clearStoredDrafts } from "@/shared/lib/composer-draft-storage";
import { setApiAuthToken, setApiAuthTokenRefresher } from "@/shared/lib/api";
import { ACCOUNT_MISSING_EVENT, signOutOnce } from "@/shared/lib/account-missing";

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
      <ApiAuthTokenBridge />
      {props.children}
    </NextAuthSessionProvider>
  );
}

function ApiAuthTokenBridge() {
  const { data: session } = useSession();

  React.useEffect(() => {
    setApiAuthToken(session?.backendAccessToken);
  }, [session?.backendAccessToken]);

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
      return fresh?.backendAccessToken;
    });
    return () => setApiAuthTokenRefresher(undefined);
  }, [session?.backendAccessToken]);

  // The backend says this browser's account no longer exists (deleted, or
  // never provisioned). No token refresh can fix that, so end the session and
  // send the user to sign in rather than leaving every request failing.
  React.useEffect(() => {
    const onAccountMissing = signOutOnce(() => {
      clearStoredDrafts();
      return signOut({ callbackUrl: "/login" });
    });
    window.addEventListener(ACCOUNT_MISSING_EVENT, onAccountMissing);
    return () => window.removeEventListener(ACCOUNT_MISSING_EVENT, onAccountMissing);
  }, []);

  return null;
}
