"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useSession } from "next-auth/react";

import { claimSharedArtifact, libraryHref } from "@/features/artifacts";
import { setApiAuthToken } from "@/shared/lib/api";
import { useWait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { Button } from "@/shared/ui/primitives/button";
import { PageLoading } from "@/shared/ui/page-loading";

/**
 * Artifact share-link redeemer, the same flow as the dataset one. The route is
 * login-gated: it attaches the bearer, redeems the token (granting the link's
 * viewer/editor tier on the library entry), then replaces into the chat with
 * its Library tab open, where the shared artifact now is.
 */
export default function ArtifactSharePage() {
  const { token } = useParams<{ token: string }>();
  const router = useRouter();
  const { data: session, status } = useSession();
  const [failed, setFailed] = useState(false);
  const [claimed, setClaimed] = useState(false);
  const wait = useWait({ key: "share-claim", active: !failed && !claimed, failed });

  useEffect(() => {
    // The root bridge may not have synced the token yet, so the claim sets it first.
    if (status === "loading") return;
    let cancelled = false;
    if (session?.backendAccessToken) setApiAuthToken(session.backendAccessToken);
    claimSharedArtifact(token)
      .then(() => {
        if (cancelled) return;
        setClaimed(true);
        router.replace(libraryHref());
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [token, status, session?.backendAccessToken, router]);

  if (failed) {
    // The dataset page's copy names no object type, so both links share it.
    return (
      <div className="flex min-h-dvh flex-col items-center justify-center gap-3 px-6 text-center">
        <h1 className="text-2xl font-bold text-foreground">
          {msg("datasets.share.not_found_title")}
        </h1>
        <p className="text-sm text-muted-foreground">{msg("datasets.share.not_found_body")}</p>
        <Button asChild variant="outline" className="mt-2 min-h-[44px]">
          <Link href="/">{msg("not_found.back_dashboard")}</Link>
        </Button>
      </div>
    );
  }

  return <PageLoading wait={wait} />;
}
