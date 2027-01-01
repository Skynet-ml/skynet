"use client";

import * as React from "react";

import { LegalDialog, type LegalDialogKind } from "@/features/legal/LegalDialog";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { ArrowUpRight, Package, Scroll, ShieldCheck } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { LicencesDialog } from "./LicencesDialog";

/** Terms, Privacy and the licences of others' code as Privacy & data rows. Each opens as a popup over Settings, so reading never leaves the app. */
export function LegalRows() {
  const [legal, setLegal] = React.useState<LegalDialogKind | "licences" | null>(null);
  const rows = [
    { kind: "terms", icon: Scroll, label: msg("legal.terms_link") },
    { kind: "privacy", icon: ShieldCheck, label: msg("legal.privacy_link") },
    // Only the desktop app ships the engine with its packages.
    ...(isLocalMode()
      ? [{ kind: "licences", icon: Package, label: msg("legal.licences.link") } as const]
      : []),
  ] as const;
  return (
    <div className="space-y-1">
      {rows.map(({ kind, icon, label }) => (
        <SettingsRow inline key={kind} icon={icon} label={label}>
          <Button variant="plain" size="icon-sm" onClick={() => setLegal(kind)} aria-label={label}>
            <ArrowUpRight
              className="size-3.5 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5"
              aria-hidden="true"
            />
          </Button>
        </SettingsRow>
      ))}
      <LegalDialog kind={legal === "licences" ? null : legal} onClose={() => setLegal(null)} />
      <LicencesDialog open={legal === "licences"} onClose={() => setLegal(null)} />
    </div>
  );
}
