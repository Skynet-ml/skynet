"use client";

import * as React from "react";

import { engineLicences, type EngineLicence } from "@/features/local-engine";
import { useWait } from "@/shared/hooks/use-wait";
import { formatMsg, msg } from "@/shared/lib/messages";
import { Disclosure } from "@/shared/ui/disclosure";
import { EmptyState } from "@/shared/ui/empty-state";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { LoadingArea } from "@/shared/ui/loading-area";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { RowsSkeleton } from "@/shared/ui/rows-skeleton";
import { SearchField } from "@/shared/ui/search-field";

function LicenceRow({ notice }: { notice: EngineLicence }) {
  const id = React.useId();
  const [open, setOpen] = React.useState(false);
  return (
    <li className="py-1">
      <Disclosure
        id={id}
        open={open}
        onOpenChange={setOpen}
        label={
          <span className="flex flex-wrap items-baseline gap-x-2">
            <bdi className="break-all">{notice.name}</bdi>
            <bdi className="text-xs font-normal text-muted-foreground">
              {[notice.version, notice.licence].filter(Boolean).join(" · ")}
            </bdi>
          </span>
        }
      >
        {open && (
          <pre
            dir="ltr"
            className="whitespace-pre-wrap break-words pb-2 text-left font-mono text-xs leading-5 text-muted-foreground"
          >
            {notice.text}
          </pre>
        )}
      </Disclosure>
    </li>
  );
}

function Licences() {
  // undefined: still loading. null: this build has no licence files.
  const [notices, setNotices] = React.useState<EngineLicence[] | null | undefined>();
  const [failed, setFailed] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  const [query, setQuery] = React.useState("");

  React.useEffect(() => {
    let active = true;
    engineLicences().then(
      (found) => active && setNotices(found),
      () => active && setFailed(true),
    );
    return () => {
      active = false;
    };
  }, [attempt]);

  const wait = useWait({
    key: "engine-licences",
    active: notices === undefined && !failed,
    failed,
  });

  if (failed)
    return (
      <InlineErrorRow
        message={msg("legal.licences.load_failed")}
        action={
          <RetryIconButton
            label={msg("settings.retry")}
            onClick={() => {
              setFailed(false);
              setAttempt((count) => count + 1);
            }}
          />
        }
      />
    );
  if (notices === undefined)
    return (
      <LoadingArea wait={wait}>
        <RowsSkeleton rows={8} rowClassName="py-3" />
      </LoadingArea>
    );
  if (notices === null) return <EmptyState variant="compact" title={msg("legal.licences.missing")} />;

  const wanted = query.trim().toLowerCase();
  const shown = notices.filter((notice) =>
    `${notice.name}\n${notice.licence}`.toLowerCase().includes(wanted),
  );
  return (
    <>
      <SearchField
        value={query}
        onValueChange={setQuery}
        placeholder={msg("legal.licences.search")}
      />
      <p role="status" className="text-xs text-muted-foreground">
        {shown.length > 0
          ? formatMsg("legal.licences.count", { count: shown.length })
          : msg("legal.licences.none")}
      </p>
      <ul className="-mx-1 min-h-0 flex-1 divide-y divide-border/40 overflow-y-auto overscroll-contain px-1">
        {shown.map((notice) => (
          <LicenceRow key={`${notice.name}@${notice.version}`} notice={notice} />
        ))}
      </ul>
    </>
  );
}

/** The licences of the packages inside the chat engine, each with its full text. */
export function LicencesDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="flex h-[calc(100dvh-4rem)] w-[calc(100vw-2rem)] flex-col sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{msg("legal.licences.link")}</DialogTitle>
          <DialogDescription>{msg("legal.licences.intro")}</DialogDescription>
        </DialogHeader>
        <Licences />
      </DialogContent>
    </Dialog>
  );
}
