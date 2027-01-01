"use client";

import * as React from "react";
import { QRCodeSVG } from "qrcode.react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { PhoneAccessState } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { CopyButton } from "@/shared/ui/copy-button";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Bone } from "@/shared/ui/skeleton";

interface Link {
  id: string;
  /** Holds the one-time code. It stays only in this dialog. */
  url: string;
  expiresAt: string;
}

/** The same one-time code on another address of this computer. */
function onAddress(url: string, address: string): string {
  const { pathname, search, hash } = new URL(url);
  return new URL(`${pathname}${search}${hash}`, address).toString();
}

function PairBody({
  addresses,
  links,
  onPaired,
}: {
  addresses: PhoneAccessState["addresses"];
  links: PhoneAccessState["links"];
  onPaired: () => void;
}) {
  const [link, setLink] = React.useState<Link | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [expired, setExpired] = React.useState(false);
  const [chosen, setChosen] = React.useState<string | null>(null);
  const address = addresses.find(({ url }) => url === chosen)?.url ?? addresses[0]?.url;

  const create = React.useCallback(async (from: string) => {
    setLink(null);
    setFailed(false);
    setExpired(false);
    try {
      setLink(await engineCall<Link>("phoneAccess", "createLink", { address: from }));
    } catch {
      setFailed(true);
    }
  }, []);
  // One code for each time the dialog opens, also when React runs the effect twice.
  const asked = React.useRef(false);
  React.useEffect(() => {
    if (asked.current || address === undefined) return;
    asked.current = true;
    void create(address);
  }, [address, create]);

  React.useEffect(() => {
    if (!link) return;
    const timer = setTimeout(() => setExpired(true), Date.parse(link.expiresAt) - Date.now());
    return () => clearTimeout(timer);
  }, [link]);

  // T3 takes a link off the list when a phone uses it, or when its time ends.
  const listed = link !== null && links.some(({ id }) => id === link.id);
  const wasListed = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (!link) return;
    if (listed) wasListed.current = link.id;
    else if (wasListed.current === link.id && Date.now() < Date.parse(link.expiresAt)) onPaired();
  }, [link, listed, onPaired]);

  if (address === undefined)
    return <InlineErrorRow message={msg("phone_access.pair.no_address")} />;
  if (failed || expired)
    return (
      <InlineErrorRow
        message={msg(failed ? "phone_access.pair.failed" : "phone_access.pair.expired")}
        action={
          <RetryIconButton label={msg("phone_access.pair.again")} onClick={() => void create(address)} />
        }
      />
    );
  const url = link && onAddress(link.url, address);
  return (
    <div className="flex flex-col items-center gap-3">
      {addresses.length > 1 && (
        <Select value={address} onValueChange={setChosen}>
          <SelectTrigger aria-label={msg("phone_access.pair.address")} className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {addresses.map((item) => (
              <SelectItem key={item.url} value={item.url}>
                <span dir="ltr">{new URL(item.url).host}</span>
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
      {url ? (
        <div className="rounded-lg bg-white p-3">
          <QRCodeSVG value={url} size={200} title={msg("phone_access.pair.qr")} />
        </div>
      ) : (
        <Bone className="size-[224px] rounded-lg" />
      )}
      <div
        dir="ltr"
        className="flex w-full items-center gap-2 rounded-lg bg-muted/40 py-1 ps-3 pe-1"
      >
        <code className="min-w-0 flex-1 truncate font-mono text-xs text-foreground">
          {address}
        </code>
        <CopyButton
          text={url ?? ""}
          disabled={!url}
          ariaLabel={msg("phone_access.pair.copy")}
          copiedAriaLabel={msg("phone_access.pair.copied")}
        />
      </div>
      <p className="text-xs text-muted-foreground">{msg("phone_access.pair.once")}</p>
    </div>
  );
}

const DESCRIPTION = {
  open: "phone_access.pair.description",
  port_in_use: "phone_access.pair.description_port",
  tailscale_failed: "phone_access.pair.description_tailscale",
  none: "phone_access.pair.description_app",
} as const;

/** The button that shows a new one-time code for a browser or T3's phone app. */
export function PairDialog({
  addresses,
  browser,
  links,
}: Pick<PhoneAccessState, "addresses" | "browser" | "links">) {
  const [open, setOpen] = React.useState(false);
  const paired = React.useCallback(() => {
    setOpen(false);
    toast.success(msg("phone_access.pair.done"), { toastId: "phone-access" });
  }, []);
  return (
    <>
      <Button size="sm" variant="outline" onClick={() => setOpen(true)}>
        {msg("phone_access.pair.button")}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md">
          <DialogTitleRow
            title={msg("phone_access.pair.title")}
            description={msg(DESCRIPTION[browser])}
          />
          <PairBody addresses={addresses} links={links} onPaired={paired} />
        </DialogContent>
      </Dialog>
    </>
  );
}
