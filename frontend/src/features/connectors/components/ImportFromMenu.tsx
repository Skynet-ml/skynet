"use client";

import * as React from "react";
import { CaretDown, DownloadSimple, Plug } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import type { ConnectorProvider, DatasetSummary } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { useSettingsModal } from "@/features/settings";
import { useMcpConnections } from "../hooks/use-connectors";
import { ConnectorImportDialog } from "./ConnectorImportDialog";
import { HuggingFaceImportDialog } from "./HuggingFaceImportDialog";
import { IMPORT_GROUPS, categoryLabel, providerMeta } from "./providers";

/** Props for {@link ImportFromMenu}. */
export interface ImportFromMenuProps {
  /** Called with the library record once an import finished, whichever provider served it. */
  onImported: (dataset: DatasetSummary, provider: ConnectorProvider) => void;
  variant?: React.ComponentProps<typeof Button>["variant"];
  size?: "default" | "sm" | "lg" | "xs";
  className?: string;
  "data-telemetry"?: string;
}

/**
 * "Import from…" button that fans out to the connected dataset connectors. It
 * owns the two dialogs (the Hugging Face picker and the generic browser), so a
 * call site only has to say what to do with the imported dataset.
 */
export function ImportFromMenu({
  onImported,
  variant = "outline",
  size,
  className,
  "data-telemetry": telemetry,
}: ImportFromMenuProps) {
  const [active, setActive] = React.useState<ConnectorProvider | null>(null);
  // Kept across closes so the generic dialog keeps its provider while it animates out.
  const [browseProvider, setBrowseProvider] = React.useState<ConnectorProvider>("github");
  // The connections are fetched the first time the menu opens, and again on every open.
  const [menuOpened, setMenuOpened] = React.useState(false);
  const { connections, refetch } = useMcpConnections(menuOpened);
  const settingsModal = useSettingsModal();
  // A dataset connection has the provider's name and no server URL. Only a
  // connected and enabled one can import.
  const ready = new Set(
    connections
      .filter((c) => !c.server_url && c.enabled && c.status === "connected")
      .map((c) => c.name),
  );
  const groups = IMPORT_GROUPS.map((group) => ({
    ...group,
    providers: group.providers.filter((id) => ready.has(id)),
  })).filter((group) => group.providers.length > 0);

  const choose = (provider: ConnectorProvider) => {
    if (provider !== "huggingface") setBrowseProvider(provider);
    setActive(provider);
  };

  return (
    <>
      <DropdownMenu
        onOpenChange={(open) => {
          if (!open) return;
          setMenuOpened(true);
          refetch();
        }}
      >
        <DropdownMenuTrigger asChild>
          <Button variant={variant} size={size} className={className} data-telemetry={telemetry}>
            <DownloadSimple className="size-4" />
            {msg("connector_import.button")}
            <CaretDown className="size-3 opacity-60" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-[15rem]">
          {groups.length === 0 && (
            <DropdownMenuItem disabled>{msg("connector_import.none")}</DropdownMenuItem>
          )}
          {groups.map((group, index) => (
            <React.Fragment key={group.category}>
              {index > 0 && <DropdownMenuSeparator />}
              <DropdownMenuLabel>{categoryLabel(group.category)}</DropdownMenuLabel>
              {group.providers.map((id) => {
                const meta = providerMeta(id);
                return (
                  <DropdownMenuItem key={id} onSelect={() => choose(id)} className="gap-2.5">
                    <span className="flex size-5 shrink-0 items-center justify-center">
                      <meta.Mark size={16} />
                    </span>
                    {meta.name}
                  </DropdownMenuItem>
                );
              })}
            </React.Fragment>
          ))}
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => settingsModal.openTo("connectors")} className="gap-2.5">
            <span className="flex size-5 shrink-0 items-center justify-center">
              <Plug className="size-4" />
            </span>
            {msg("connector_import.connect_more")}
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>

      <HuggingFaceImportDialog
        open={active === "huggingface"}
        onOpenChange={(open) => {
          if (!open) setActive(null);
        }}
        onImported={(dataset) => onImported(dataset, "huggingface")}
      />
      <ConnectorImportDialog
        provider={browseProvider}
        open={active !== null && active !== "huggingface"}
        onOpenChange={(open) => {
          if (!open) setActive(null);
        }}
        onImported={(dataset) => onImported(dataset, browseProvider)}
      />
    </>
  );
}
