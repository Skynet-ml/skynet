"use client";

/**
 * Terms or Privacy in a popup, so the app opens them without leaving the
 * current screen. The /terms and /privacy pages stay for direct links.
 */

import * as React from "react";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Skeleton } from "@/shared/ui/skeleton";
import { dirForLocale } from "@/shared/lib/locale";
import { msg } from "@/shared/lib/messages";
import { getActiveLocale } from "@/shared/lib/runtime-locale";
import {
  getActiveMessages,
  mergeClientMessages,
  type UiCatalog,
} from "@/shared/lib/runtime-messages";
import { LegalDocumentBody } from "./LegalDocument";
import { PRIVACY_POLICY } from "./privacy-content";
import { TERMS_OF_SERVICE } from "./terms-content";

export type LegalDialogKind = "terms" | "privacy";

// Any legal body key tells whether the page catalog already has the legal strings.
const hasLegalMessages = () => "legal.chrome.sections" in getActiveMessages();

/** Show one legal document in a large scrollable dialog; `kind: null` closes it. */
export function LegalDialog({
  kind,
  onClose,
}: {
  kind: LegalDialogKind | null;
  onClose: () => void;
}) {
  const [ready, setReady] = React.useState(hasLegalMessages);
  const [failed, setFailed] = React.useState(false);

  React.useEffect(() => {
    if (kind === null || ready) return;
    let active = true;
    setFailed(false);
    fetch(`/legal-messages?locale=${getActiveLocale()}`)
      .then((res) => {
        if (!res.ok) throw new Error(`legal messages: ${res.status}`);
        return res.json() as Promise<UiCatalog>;
      })
      .then(
        (legal) => {
          mergeClientMessages(legal);
          if (active) setReady(true);
        },
        () => {
          if (active) setFailed(true);
        },
      );
    return () => {
      active = false;
    };
  }, [kind, ready]);

  const document = kind === "privacy" ? PRIVACY_POLICY : TERMS_OF_SERVICE;
  return (
    <Dialog open={kind !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        aria-describedby={undefined}
        dir={dirForLocale(getActiveLocale())}
        // pt-14 keeps a band for the close X above the scrolling text, as in Downloads.
        className="h-[calc(100dvh-4rem)] w-[calc(100vw-2rem)] gap-0 overflow-hidden p-0 pt-14 sm:max-w-5xl"
      >
        <DialogTitle className="sr-only">
          {msg(kind === "privacy" ? "legal.privacy_link" : "legal.terms_link")}
        </DialogTitle>
        <div className="min-h-0 overflow-y-auto overscroll-contain px-3 pb-3 text-foreground sm:px-4 sm:pb-4">
          {kind && ready ? (
            <LegalDocumentBody document={document} kind={kind} compact />
          ) : kind && failed ? (
            <p role="alert" className="py-8 text-center text-sm text-muted-foreground">
              {msg("legal.load_failed")}
            </p>
          ) : kind ? (
            <SkeletonStatus>
              <Skeleton height={260} borderRadius={16} containerClassName="block leading-none" />
              {Array.from({ length: 3 }, (_, section) => (
                <div key={section} className="mx-auto max-w-4xl pt-10">
                  <div className="mb-3 text-lg">
                    <Skeleton width="38%" />
                  </div>
                  <div className="text-base leading-7">
                    <Skeleton count={3} />
                    <Skeleton width="64%" />
                  </div>
                </div>
              ))}
            </SkeletonStatus>
          ) : null}
        </div>
      </DialogContent>
    </Dialog>
  );
}
