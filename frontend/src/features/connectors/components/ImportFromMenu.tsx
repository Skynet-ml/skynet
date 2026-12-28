"use client";

import * as React from "react";
import { CaretDown, CloudArrowDown, Plug } from "@/shared/ui/icons";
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
import { useWait } from "@/shared/hooks/use-wait";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { msg } from "@/shared/lib/messages";
import { RowsSkeleton } from "@/shared/ui/rows-skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useSettingsActions } from "@/features/settings";
import { useConnectors, useMcpConnections } from "../hooks/use-connectors";
import { ConnectorImportDialog } from "./ConnectorImportDialog";
import { HuggingFaceImportDialog } from "./HuggingFaceImportDialog";
import { IMPORT_GROUPS, categoryLabel, importProviders, providerMeta } from "./providers";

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
  const { connections, refetch, ...own } = useMcpConnections(menuOpened);
  const links = useConnectors(menuOpened);
  const settingsModal = useSettingsActions();
  const ready = importProviders(connections, links.byProvider);
  const groups = IMPORT_GROUPS.map((group) => ({
    ...group,
    providers: group.providers.filter((id) => ready.has(id)),
  })).filter((group) => group.providers.length > 0);

  // Hugging Face shows at once; the linked providers come after both reads.
  const loading = own.loading || links.loading;
  const failed = own.error || own.hostedFailed || links.error;
  const loaded = !loading && !failed && links.connectors.length > 0;
  useRememberedCount("import-menu", loaded ? ready.size : null);
  const pending = Math.max(0, useSkeletonRows("import-menu", 32, 2) - ready.size);
  const wait = useWait({ key: "mcp:import-menu", active: loading, failed, typicalMs: 2000 });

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
          links.refetch();
        }}
      >
        <DropdownMenuTrigger asChild>
          <Button variant={variant} size={size} className={className} data-telemetry={telemetry}>
            <CloudArrowDown className="size-4" />
            {msg("connector_import.button")}
            <CaretDown className="size-3 opacity-60" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-[15rem]">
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
          {loading && pending > 0 && (
            <div className="relative">
              <WaitProgress floating wait={wait} label={msg("share.loading")} />
              <RowsSkeleton rows={pending} rowClassName="gap-2.5 px-2.5 py-2" icon={20} />
            </div>
          )}
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => settingsModal.openTo("connectors")} className="gap-2.5">
            <span className="flex size-5 shrink-0 items-center justify-center">
              <Plug className="size-4 shrink-0 text-muted-foreground" aria-hidden />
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
