"use client";

/**
 * Terms or Privacy in a popup, so the app opens them without leaving the
 * current screen. The /terms and /privacy pages stay for direct links.
 */

import * as React from "react";
import { useWait } from "@/shared/hooks/use-wait";
import { LoadingArea } from "@/shared/ui/loading-area";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone, Skeleton } from "@/shared/ui/skeleton";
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

/** A bone on the filled hero card, in a line of the given height. */
function HeroBone({ line, className }: { line: string; className: string }) {
  return (
    <span className={`flex items-center ${line}`}>
      <Bone className={`bg-primary-foreground/20 ${className}`} />
    </span>
  );
}

/** The compact `LegalDocumentBody`: the hero card with its three facts, then the sections. */
function LegalSkeleton() {
  const locale = getActiveLocale();
  return (
    <SkeletonStatus>
      {/* Every language but English starts with the translation notice. */}
      {locale !== "en" && !locale.startsWith("en-") && (
        <div className="mb-4 text-sm leading-6">
          <Skeleton width="70%" />
        </div>
      )}
      <div className="rounded-2xl bg-primary-fill px-6 py-8 sm:px-10 sm:py-10">
        <div className="grid gap-8 md:grid-cols-[minmax(0,1fr)_14rem] md:items-end">
          <div className="max-w-4xl">
            <HeroBone line="h-[clamp(2.2rem,5.9vw,3.43rem)]" className="h-3/4 w-2/3" />
            <div className="mt-6 max-w-[72ch]">
              {["w-full", "w-full", "w-full", "w-full", "w-1/2"].map((width, i) => (
                <HeroBone key={i} line="h-7 sm:h-8" className={`h-4 ${width}`} />
              ))}
            </div>
          </div>
          <div className="grid grid-cols-1 gap-x-5 gap-y-6 border-t border-background/15 pt-6 sm:grid-cols-3 md:grid-cols-1 md:border-s md:border-t-0 md:ps-6 md:pt-0">
            {Array.from({ length: 3 }, (_, i) => (
              <div key={i} className="flex items-start gap-3">
                <Bone className="mt-0.5 size-4 rounded-sm bg-primary-foreground/20" />
                <div>
                  <HeroBone line="h-4" className="h-3 w-24" />
                  <HeroBone line="mt-1 h-5" className="h-3.5 w-28" />
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
      <div className="max-w-[78ch] py-10">
        {Array.from({ length: 3 }, (_, section) => (
          <div
            key={section}
            className="border-b border-border/60 py-10 first:pt-0 last:border-b-0 last:pb-0"
          >
            <div className="grid grid-cols-[2.75rem_minmax(0,1fr)] items-start gap-4 sm:grid-cols-[3rem_minmax(0,1fr)] sm:gap-5">
              <span className="grid size-11 place-items-center sm:size-12">
                <Bone className="size-5 rounded-sm" />
              </span>
              <div className="pt-0.5">
                <div className="text-[0.6875rem]">
                  <Skeleton width={16} />
                </div>
                <div className="mt-1 text-2xl leading-tight sm:text-[1.75rem]">
                  <Skeleton width="55%" />
                </div>
              </div>
            </div>
            <div className="mt-6 text-base leading-7 sm:ps-[4.25rem]">
              <Skeleton count={3} />
              <Skeleton width="64%" />
            </div>
          </div>
        ))}
      </div>
    </SkeletonStatus>
  );
}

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

  const wait = useWait({
    key: "legal-messages",
    active: kind !== null && !ready && !failed,
    // A popup that closes first ends the wait too.
    failed: failed || kind === null,
  });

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
            <LoadingArea wait={wait}>
              <LegalSkeleton />
            </LoadingArea>
          ) : null}
        </div>
      </DialogContent>
    </Dialog>
  );
}
