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
import { CheckboxIndicator } from "@/shared/ui/select-checkbox";
import { Bone } from "@/shared/ui/skeleton";

import { ownOptions, presetScopes, toggleScope } from "../lib/scopes";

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

/**
 * A way to this computer: its network, Tailscale or the public address of T3 Connect. The tunnel of T3 Connect
 * forwards only the port of the engine, so a browser does not find the page there.
 */
type Address = { readonly url: string; readonly appOnly?: boolean };

const PRESETS = [
  ["read-only", "phone_access.pair.read_only"],
  ["standard", "phone_access.pair.standard"],
] as const;

/** What the new link lets the device do, as in T3's own dialog. */
function ScopeChoice({ onCreate }: { onCreate: (scopes: readonly string[]) => void }) {
  const [options] = React.useState(ownOptions);
  const [chosen, setChosen] = React.useState(() => presetScopes("standard", options));
  const isChosen = (scopes: readonly string[]) =>
    scopes.length === chosen.length && scopes.every((scope) => chosen.includes(scope));
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1">
          <p className="text-sm text-foreground">{msg("phone_access.pair.permissions")}</p>
          <p className="text-xs text-muted-foreground">{msg("phone_access.pair.permissions_hint")}</p>
        </div>
        {PRESETS.map(([preset, label]) => {
          const scopes = presetScopes(preset, options);
          return (
            <Button
              key={preset}
              size="sm"
              variant={isChosen(scopes) ? "secondary" : "ghost"}
              aria-pressed={isChosen(scopes)}
              onClick={() => setChosen(scopes)}
            >
              {msg(label)}
            </Button>
          );
        })}
      </div>
      <ul className="max-h-[45vh] overflow-y-auto border border-border/60">
        {options.map(({ scope, title, hint, warning }) => {
          const checked = chosen.includes(scope);
          return (
            <li key={scope}>
              <label className="group flex cursor-pointer items-start gap-3 px-3 py-2 hover:bg-accent/60">
                <input
                  type="checkbox"
                  className="peer sr-only"
                  checked={checked}
                  onChange={() => setChosen(toggleScope(chosen, scope))}
                />
                <CheckboxIndicator checked={checked} />
                <span className="min-w-0 flex-1 text-sm">
                  {msg(title)}
                  <span className="block text-xs text-muted-foreground">{msg(hint)}</span>
                  {checked && warning && <span className="block text-xs text-[var(--warning)]">{msg(warning)}</span>}
                </span>
              </label>
            </li>
          );
        })}
      </ul>
      {chosen.length === 0 && (
        <p role="status" className="text-xs text-muted-foreground">
          {msg("phone_access.pair.no_permission")}
        </p>
      )}
      <Button disabled={chosen.length === 0} onClick={() => onCreate(chosen)}>
        {msg("phone_access.pair.create")}
      </Button>
    </div>
  );
}

function PairBody({
  addresses,
  address,
  setChosen,
  links,
  onPaired,
}: {
  addresses: readonly Address[];
  address: string | undefined;
  setChosen: (url: string) => void;
  links: PhoneAccessState["links"];
  onPaired: () => void;
}) {
  const [link, setLink] = React.useState<Link | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [expired, setExpired] = React.useState(false);
  const [scopes, setScopes] = React.useState<readonly string[] | null>(null);

  const create = async (from: string, chosen: readonly string[]) => {
    setScopes(chosen);
    setLink(null);
    setFailed(false);
    setExpired(false);
    try {
      setLink(await engineCall<Link>("phoneAccess", "createLink", { address: from, scopes: chosen }));
    } catch {
      setFailed(true);
    }
  };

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
  if (!scopes) return <ScopeChoice onCreate={(chosen) => void create(address, chosen)} />;
  if (failed || expired)
    return (
      <InlineErrorRow
        message={msg(failed ? "phone_access.pair.failed" : "phone_access.pair.expired")}
        action={
          <RetryIconButton label={msg("phone_access.pair.again")} onClick={() => void create(address, scopes)} />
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
  none: "phone_access.pair.description_app",
} as const;

/** About the Tailscale address only: a browser on the local network does not need it. */
const TAILSCALE = {
  starting: "phone_access.pair.tailscale_starting",
  failed: "phone_access.pair.tailscale_failed",
} as const;

/** The button that shows a new one-time code for a browser or T3's phone app. */
export function PairDialog({
  addresses,
  browser,
  browserTailscale,
  links,
}: { addresses: readonly Address[] } & Pick<PhoneAccessState, "browser" | "browserTailscale" | "links">) {
  const [open, setOpen] = React.useState(false);
  const [chosen, setChosen] = React.useState<string | null>(null);
  const address = addresses.find(({ url }) => url === chosen) ?? addresses[0];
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
            description={msg(DESCRIPTION[address?.appOnly ? "none" : browser])}
          />
          {browserTailscale && !address?.appOnly && (
            <p role="status" className="text-xs text-muted-foreground">
              {msg(TAILSCALE[browserTailscale])}
            </p>
          )}
          <PairBody addresses={addresses} address={address?.url} setChosen={setChosen} links={links} onPaired={paired} />
        </DialogContent>
      </Dialog>
    </>
  );
}
