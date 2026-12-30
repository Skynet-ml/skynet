"use client";

import * as React from "react";
import { CloudArrowDown, Plug } from "@/shared/ui/icons";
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
import { rememberLayout, useLayoutHint } from "@/shared/lib/layout-hint";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Skeleton } from "@/shared/ui/skeleton";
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
  size?: "icon" | "icon-sm";
  className?: string;
  "data-telemetry"?: string;
}

const LAYOUT_KEY = "import-menu";

/** The place of one provider while the lists load. */
function ProviderBone() {
  return (
    <div
      aria-hidden="true"
      className="flex min-h-[44px] items-center gap-2.5 p-2 text-sm lg:min-h-0 any-pointer-coarse:min-h-[44px]"
    >
      <Skeleton
        width={20}
        height={20}
        borderRadius={0}
        containerClassName="shrink-0 leading-none"
      />
      <div className="min-w-0 flex-1">
        <Skeleton width="50%" />
      </div>
    </div>
  );
}

/**
 * "Import from…" icon button that fans out to the connected dataset connectors. It
 * owns the two dialogs (the Hugging Face picker and the generic browser), so a
 * call site only has to say what to do with the imported dataset.
 */
export function ImportFromMenu({
  onImported,
  variant = "ghost",
  size = "icon-sm",
  className,
  "data-telemetry": telemetry,
}: ImportFromMenuProps) {
  const [active, setActive] = React.useState<ConnectorProvider | null>(null);
  // Kept across closes so the generic dialog keeps its provider while it animates out.
  const [browseProvider, setBrowseProvider] = React.useState<ConnectorProvider>("github");
  // The connections are fetched the first time the menu opens, and again on every open.
  const [menuOpened, setMenuOpened] = React.useState(false);
  const [menuOpen, setMenuOpen] = React.useState(false);
  const { connections, refetch, ...own } = useMcpConnections(menuOpened);
  const links = useConnectors(menuOpened);
  const settingsModal = useSettingsActions();
  const ready = importProviders(connections, links.byProvider);

  // Hugging Face shows at once; the linked providers come after both reads.
  const loading = own.loading || links.loading;
  const failed = own.error || own.hostedFailed || links.error;
  const loaded = !loading && !failed && links.connectors.length > 0;
  React.useEffect(() => {
    if (loaded) rememberLayout(LAYOUT_KEY, [...ready]);
  });
  const hint = useLayoutHint<unknown>(LAYOUT_KEY);
  const remembered = Array.isArray(hint) ? hint : null;
  // A provider that showed last time keeps its place, in its own group, until the reads end.
  const isPending = (id: ConnectorProvider) =>
    loading && !ready.has(id) && !!remembered?.includes(id);
  const groups = IMPORT_GROUPS.map((group) => ({
    ...group,
    providers: group.providers.filter((id) => ready.has(id) || isPending(id)),
  })).filter((group) => group.providers.length > 0);
  const firstPending = groups.flatMap((group) => group.providers).find(isPending);
  const wait = useWait({
    key: "mcp:import-menu",
    // Each open of the menu reads the lists again.
    subject: `${own.request}:${links.request}`,
    active: loading && menuOpen,
    // A menu that closes before the answer teaches no time.
    failed: failed || !menuOpen,
    typicalMs: 2000,
  });
  const waitLine = <WaitProgress floating wait={wait} label={msg("share.loading")} />;

  const choose = (provider: ConnectorProvider) => {
    if (provider !== "huggingface") setBrowseProvider(provider);
    setActive(provider);
  };

  return (
    <>
      <DropdownMenu
        onOpenChange={(open) => {
          setMenuOpen(open);
          if (!open) return;
          setMenuOpened(true);
          refetch();
          links.refetch();
        }}
      >
        <DropdownMenuTrigger asChild>
          <Button
            variant={variant}
            size={size}
            className={cn("text-muted-foreground hover:text-foreground", className)}
            aria-label={msg("connector_import.button")}
            data-telemetry={telemetry}
          >
            <CloudArrowDown className="size-4 group-hover/btn:translate-y-0.5" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-[15rem]">
          {groups.map((group, index) => (
            <React.Fragment key={group.category}>
              {index > 0 && <DropdownMenuSeparator />}
              {group.providers.every(isPending) ? (
                <DropdownMenuLabel aria-hidden="true">
                  <Skeleton width={72} />
                </DropdownMenuLabel>
              ) : (
                <DropdownMenuLabel>{categoryLabel(group.category)}</DropdownMenuLabel>
              )}
              {group.providers.map((id) => {
                if (isPending(id))
                  return (
                    <div key={id} className="relative">
                      {id === firstPending && (
                        <>
                          <span role="status" className="sr-only">
                            {msg("share.loading")}
                          </span>
                          {waitLine}
                        </>
                      )}
                      <ProviderBone />
                    </div>
                  );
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
          {/* Before the first full read, nothing says which providers come. */}
          {loading && remembered === null && (
            <div className="relative">
              {waitLine}
              <SkeletonStatus>
                <DropdownMenuLabel>
                  <Skeleton width={72} />
                </DropdownMenuLabel>
                <ProviderBone />
                <ProviderBone />
              </SkeletonStatus>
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
