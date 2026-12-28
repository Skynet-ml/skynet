"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { Desktop, Trash } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { prefetchResource, useCachedResource } from "@/shared/hooks/use-cached-resource";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { msg, formatMsg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { TextBone } from "@/shared/ui/skeleton";
import { listDesktopLinks, removeDesktopLink, type DesktopLinkInfo } from "@/shared/lib/api";
import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { CardRowsSkeleton } from "./CardRowsSkeleton";
import { LoadingArea } from "@/shared/ui/loading-area";

/**
 * The rows of the Linked Macs list. It has no state, so a render test can
 * check it with fixed links.
 */
export function LinkedMacsList({
  links,
  formatDate,
  removing,
  onRemove,
}: {
  links: DesktopLinkInfo[];
  formatDate: (iso: string) => string;
  removing: string | null;
  onRemove: (link: DesktopLinkInfo) => void;
}) {
  if (links.length === 0) {
    return (
      <p className="ps-7 text-xs text-muted-foreground">{msg("settings.security.macs.empty")}</p>
    );
  }
  // A date that wraps goes to the next line as a whole.
  const wholeDate = (iso: string) => formatDate(iso).replace(/\s/g, "\u00a0");
  return (
    <RowList className="flex flex-col gap-2.5 ps-7">
      {links.map((link) => (
        <RemovableRow
          key={link.link_id}
          className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5"
        >
          {/* The box starts at the page's start edge; the name inside keeps its own direction. */}
          <div className="flex min-w-0 flex-col items-start">
            <p
              dir="auto"
              title={link.device_name}
              className="max-w-full truncate text-sm font-medium text-foreground"
            >
              {link.device_name}
            </p>
            <p className="text-xs text-muted-foreground">
              {link.client_kind === "phone" && `${msg("settings.security.macs.iphone")} · `}
              {formatMsg("settings.security.macs.linked", { date: wholeDate(link.created_at) })}
              {" · "}
              {link.last_used_at
                ? formatMsg("settings.security.macs.last_used", {
                    date: wholeDate(link.last_used_at),
                  })
                : msg("settings.security.macs.never_used")}
            </p>
          </div>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={formatMsg("settings.security.macs.remove_aria", { name: link.device_name })}
            disabled={removing !== null}
            onClick={() => onRemove(link)}
            className="shrink-0 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
          >
            {removing === link.link_id ? <Spinner /> : <Trash className="size-4" />}
          </Button>
        </RemovableRow>
      ))}
    </RowList>
  );
}

const LINKED_MACS_KEY = "settings:linked-macs";
const readLinkedMacs = timedRead(LINKED_MACS_KEY, listDesktopLinks);

/** Start the linked Macs read before the Security tab opens, so the list shows at once. */
export function prefetchLinkedMacs(): void {
  void prefetchResource(LINKED_MACS_KEY, readLinkedMacs).catch(() => undefined);
}

/**
 * Settings > Security: the Macs and iPhones linked to this account. The link
 * notice email sends the user here to remove a device they do not know.
 */
export function LinkedMacsSection({ formatDate }: { formatDate: (iso: string) => string }) {
  const { data, failed, set: setLinks } = useCachedResource(LINKED_MACS_KEY, readLinkedMacs);
  const links = data ?? null;
  const wait = useFirstLoadWait(LINKED_MACS_KEY, links === null && !failed, failed);
  const bones = useSkeletonRows(LINKED_MACS_KEY, 58, 1);
  useRememberedCount(LINKED_MACS_KEY, links ? links.length : null);
  const [confirm, setConfirm] = React.useState<DesktopLinkInfo | null>(null);
  const [removing, setRemoving] = React.useState<string | null>(null);

  async function remove(link: DesktopLinkInfo) {
    setRemoving(link.link_id);
    try {
      await removeDesktopLink(link.link_id);
      toast.success(
        msg(
          link.client_kind === "phone"
            ? "settings.security.macs.iphone_removed"
            : "settings.security.macs.removed",
        ),
      );
      setConfirm(null);
      setLinks(links?.filter((l) => l.link_id !== link.link_id) ?? []);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.security.error")));
    } finally {
      setRemoving(null);
    }
  }

  const confirmPhone = confirm?.client_kind === "phone";

  // A first load that fails hides the section; the rest of the Security tab still works.
  if (links === null && failed) return null;

  return (
    <>
      <SettingsRow
        inline
        icon={Desktop}
        label={msg("settings.security.macs.label")}
        description={msg("settings.security.macs.description")}
      >
        <span />
      </SettingsRow>
      {links ? (
        <LinkedMacsList
          links={links}
          formatDate={formatDate}
          removing={removing}
          onRemove={setConfirm}
        />
      ) : (
        <LoadingArea wait={wait}>
          {bones > 0 ? (
            <CardRowsSkeleton rows={bones} />
          ) : (
            // The empty list is one line, so its bone is one line too.
            <SkeletonStatus className="ps-7 text-xs">
              <TextBone>{msg("settings.security.macs.empty")}</TextBone>
            </SkeletonStatus>
          )}
        </LoadingArea>
      )}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(open) => !open && setConfirm(null)}
        title={msg(
          confirmPhone
            ? "settings.security.macs.iphone_confirm_title"
            : "settings.security.macs.confirm_title",
        )}
        description={formatMsg(
          confirmPhone
            ? "settings.security.macs.iphone_confirm_body"
            : "settings.security.macs.confirm_body",
          { name: confirm?.device_name ?? "" },
        )}
        confirmLabel={msg("settings.security.macs.remove")}
        cancelLabel={msg("settings.security.macs.cancel")}
        onConfirm={() => confirm && void remove(confirm)}
        variant="danger"
        pending={removing !== null}
      />
    </>
  );
}
