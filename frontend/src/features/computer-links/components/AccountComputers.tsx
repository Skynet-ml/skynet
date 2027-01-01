"use client";

import * as React from "react";

import type { AccountComputer, EmailSignIn, LinkedComputer } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { Desktop } from "@/shared/ui/icons";
import { SETTINGS_ICON_CLASS } from "@/shared/ui/settings-row";
import { AccountConnectDialog } from "./AccountConnectDialog";

/**
 * The other computers of the T3 Connect account that this one does not use yet.
 * The service gives their list. A sign-in by email connects to one that has a public address.
 */
export function AccountComputers({
  computers,
  linked,
  emailSignIn,
  onConnected,
}: {
  computers: readonly AccountComputer[];
  linked: readonly LinkedComputer[];
  emailSignIn: EmailSignIn;
  onConnected: () => void;
}) {
  const known = new Set(linked.filter(({ status }) => status !== "expired").map(({ environmentId }) => environmentId));
  const others = computers.filter(({ id, here }) => !here && !known.has(id));
  if (others.length === 0) return null;
  return (
    <div>
      <p id="computer-links-account" className="ps-7 text-sm text-foreground">
        {msg("computer_links.account.title")}
      </p>
      <p className="ps-7 text-xs text-pretty text-muted-foreground">{msg("computer_links.account.hint")}</p>
      <ul aria-labelledby="computer-links-account" className="ps-7">
        {others.map((computer) => {
          const { id, name, address } = computer;
          return (
            <li key={id} className="flex items-center gap-3 py-2">
              <Desktop className={SETTINGS_ICON_CLASS} aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <p dir="auto" title={name} className="truncate text-sm text-foreground">
                  {name}
                </p>
                <p className="text-xs text-pretty text-muted-foreground">
                  {address ? (
                    <bdi dir="ltr" className="break-all">
                      {new URL(address).host}
                    </bdi>
                  ) : (
                    msg("computer_links.account.no_address")
                  )}
                </p>
              </div>
              {address && (
                <AccountConnectDialog computer={computer} emailSignIn={emailSignIn} onConnected={onConnected} />
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
