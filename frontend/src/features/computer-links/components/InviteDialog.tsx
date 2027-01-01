"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall } from "@/features/local-engine";
import type { LinkAccess } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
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
import { problemText } from "../text";
import { AccessSelect } from "./AccessSelect";

/** A way to this computer: its network, Tailscale or the public address of T3 Connect. */
type Address = { readonly url: string };

interface Invite {
  /** What ends the code early. A code of a linked computer has none. */
  id?: string;
  /** One-time and secret. It stays only in this dialog. */
  code: string;
  expiresAt: string;
  /** The name of the computer that the code links to. */
  name: string;
}

/** With `linked` the code is for that computer, which has its own address. */
function InviteBody({
  addresses = [],
  linked,
  onDone,
}: {
  addresses?: readonly Address[];
  linked?: string;
  onDone: () => void;
}) {
  const [picked, setPicked] = React.useState<string | null>(null);
  const address = addresses.find(({ url }) => url === picked)?.url ?? addresses[0]?.url;
  const [access, setAccess] = React.useState<LinkAccess>("approval-required");
  const [invite, setInvite] = React.useState<Invite | null>(null);
  const [making, setMaking] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    if (!invite) return;
    const timer = setTimeout(() => {
      setInvite(null);
      setError(msg("computer_links.invite.expired"));
    }, Date.parse(invite.expiresAt) - Date.now());
    return () => clearTimeout(timer);
  }, [invite]);

  if (address === undefined && !linked) return <InlineErrorRow message={msg("computer_links.invite.no_address")} />;
  const create = async () => {
    setMaking(true);
    setError(null);
    try {
      setInvite(
        linked
          ? await engineCall<Invite>("computerLinks", "inviteTo", linked, access)
          : await engineCall<Invite>("computerLinks", "invite", { address, access }),
      );
    } catch (failure) {
      setError(
        linked && failure instanceof EngineError
          ? problemText(failure.reason)
          : msg("computer_links.invite.failed"),
      );
    } finally {
      setMaking(false);
    }
  };
  const cancel = async (id: string) => {
    try {
      await engineCall<void>("phoneAccess", "cancelLink", id);
      onDone();
    } catch {
      toast.error(msg("computer_links.remove_failed"), { toastId: "computer-links" });
    }
  };
  if (invite)
    return (
      <div className="flex min-w-0 flex-col gap-3">
        <div dir="ltr" className="flex min-w-0 items-center gap-2 border border-border/60 py-1 ps-3 pe-1">
          <code className="min-w-0 flex-1 truncate font-mono text-xs text-foreground">{invite.code}</code>
          <CopyButton
            text={invite.code}
            ariaLabel={msg("computer_links.invite.copy")}
            copiedAriaLabel={msg("computer_links.invite.copied")}
          />
        </div>
        {invite.name && (
          <p className="text-xs text-pretty text-foreground">
            {msg(linked ? "computer_links.invite_to.name" : "computer_links.invite.name", { name: invite.name })}
          </p>
        )}
        <p className="text-xs text-pretty text-muted-foreground">
          {msg("computer_links.invite.once", {
            time: new Date(invite.expiresAt).toLocaleTimeString(getActiveIntlLocale(), { hour: "2-digit", minute: "2-digit" }),
          })}
        </p>
        <div className="flex justify-end gap-2">
          {invite.id !== undefined && (
            <Button size="sm" variant="ghost" onClick={() => void cancel(invite.id!)}>
              {msg("computer_links.invite.cancel")}
            </Button>
          )}
          <Button size="sm" onClick={onDone}>
            {msg("computer_links.invite.done")}
          </Button>
        </div>
      </div>
    );
  return (
    <div className="flex min-w-0 flex-col gap-3">
      {addresses.length > 1 && (
        <Select value={address} onValueChange={setPicked}>
          <SelectTrigger aria-label={msg("computer_links.invite.address")} className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {addresses.map(({ url }) => (
              <SelectItem key={url} value={url}>
                <span dir="ltr">{new URL(url).host}</span>
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
      <div className="flex flex-col gap-1.5">
        <span className="text-xs text-muted-foreground">{msg("computer_links.access")}</span>
        <AccessSelect value={access} onChange={setAccess} label={msg("computer_links.access")} disabled={making} />
      </div>
      {error && <InlineErrorRow message={error} />}
      <div className="flex justify-end">
        <Button size="sm" disabled={making} onClick={() => void create()}>
          {msg("computer_links.invite.create")}
        </Button>
      </div>
    </div>
  );
}

/** Makes a one-time code that lets another computer use this one. */
export function InviteDialog({ addresses }: { addresses: readonly Address[] }) {
  const [open, setOpen] = React.useState(false);
  return (
    <>
      <Button size="sm" variant="outline" onClick={() => setOpen(true)}>
        {msg("computer_links.invite.button")}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md">
          <DialogTitleRow
            title={msg("computer_links.invite.title")}
            description={msg("computer_links.invite.description")}
          />
          <InviteBody addresses={addresses} onDone={() => setOpen(false)} />
        </DialogContent>
      </Dialog>
    </>
  );
}

/** Makes a one-time code of a linked computer, so that a third computer can use it. Nobody has to go to that computer. */
export function InviteToDialog({ environmentId, name }: { environmentId: string; name: string }) {
  const [open, setOpen] = React.useState(false);
  const title = msg("computer_links.invite_to.title", { name });
  return (
    <>
      <Button size="sm" variant="ghost" aria-label={title} onClick={() => setOpen(true)}>
        {msg("computer_links.invite.button")}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md">
          <DialogTitleRow title={title} description={msg("computer_links.invite_to.description", { name })} />
          <InviteBody linked={environmentId} onDone={() => setOpen(false)} />
        </DialogContent>
      </Dialog>
    </>
  );
}
