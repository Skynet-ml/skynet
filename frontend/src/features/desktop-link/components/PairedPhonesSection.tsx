"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { prefetchResource, useCachedResource } from "@/shared/hooks/use-cached-resource";
import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import {
  listPhoneControlComputers,
  removePairedPhone,
  removePhoneControlComputer,
  type PairedPhone,
  type PhoneControlComputer,
} from "@/shared/lib/api";
import { rememberLayout, useLayoutHint } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Desktop, DeviceMobile, Trash } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { LoadingArea } from "@/shared/ui/loading-area";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { SettingsRow } from "@/shared/ui/settings-row";
import { IconButtonBone, Skeleton, TextBone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";

type Pairing = { phone: PairedPhone; computer: PhoneControlComputer };
/** What the person removes: one phone of a computer, or the computer itself. */
type Removal = { phone: PairedPhone | null; computer: PhoneControlComputer };

/**
 * The rows of the paired phones list. It has no state, so a render test can
 * check it with fixed computers.
 */
export function PairedPhonesList({
  computers,
  formatDate,
  removing,
  onRemove,
}: {
  computers: PhoneControlComputer[];
  formatDate: (iso: string) => string;
  removing: string | null;
  onRemove: (pairing: Pairing) => void;
}) {
  const pairings = computers.flatMap((computer) =>
    computer.phones.map((phone) => ({ phone, computer })),
  );
  if (pairings.length === 0) {
    return (
      <p className="ps-7 text-xs text-muted-foreground">{msg("settings.security.phones.empty")}</p>
    );
  }
  return (
    <RowList className="flex flex-col gap-2.5 ps-7">
      {pairings.map(({ phone, computer }) => (
        <RemovableRow
          key={phone.id}
          className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5"
        >
          <div className="flex min-w-0 flex-col items-start">
            <p
              dir="auto"
              title={phone.name}
              className="max-w-full truncate text-sm font-medium text-foreground"
            >
              {phone.name}
            </p>
            <p className="text-xs text-muted-foreground">
              {formatMsg("settings.security.phones.paired", {
                computer: computer.name,
                date: formatDate(phone.created_at).replace(/\s/g, "\u00a0"),
              })}
            </p>
            {/* The line of a removed computer says how to stop a direct connection. It can be online. */}
            {!computer.removed && (phone.removed || phone.signed_out) && (
              <p role="status" className="text-xs text-foreground">
                {msg(
                  phone.removed
                    ? "settings.security.phones.offline"
                    : "settings.security.phones.signed_out",
                )}
              </p>
            )}
          </div>
          {!phone.removed && (
            <RemoveButton
              wait="paired-phone-remove"
              name={phone.name}
              pending={removing === phone.id}
              disabled={removing !== null}
              onClick={() => onRemove({ phone, computer })}
            />
          )}
        </RemovableRow>
      ))}
    </RowList>
  );
}

/** The rows of the computers with phone control, also without state. */
export function PhoneControlComputersList({
  computers,
  formatDate,
  removing,
  onRemove,
}: {
  computers: PhoneControlComputer[];
  formatDate: (iso: string) => string;
  removing: string | null;
  onRemove: (computer: PhoneControlComputer) => void;
}) {
  return (
    <RowList className="flex flex-col gap-2.5 ps-7">
      {computers.map((computer) => (
        <RemovableRow
          key={computer.id}
          className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5"
        >
          <div className="flex min-w-0 flex-col items-start">
            <p
              dir="auto"
              title={computer.name}
              className="max-w-full truncate text-sm font-medium text-foreground"
            >
              {computer.name}
            </p>
            <p className="text-xs text-muted-foreground">
              {computer.removed ? (
                msg("settings.security.computers.removed")
              ) : (
                <>
                  {msg(
                    computer.signed_out
                      ? "settings.security.computers.signed_out"
                      : computer.enabled
                        ? "settings.security.computers.on"
                        : "settings.security.computers.off",
                  )}
                  {" · "}
                  {formatMsg("settings.security.macs.last_used", {
                    date: formatDate(computer.last_seen_at).replace(/\s/g, "\u00a0"),
                  })}
                </>
              )}
            </p>
          </div>
          {!computer.removed && (
            <RemoveButton
              wait="phone-computer-remove"
              name={computer.name}
              pending={removing === computer.removal_id}
              disabled={removing !== null}
              onClick={() => onRemove(computer)}
            />
          )}
        </RemovableRow>
      ))}
    </RowList>
  );
}

function RemoveButton({
  wait,
  name,
  pending,
  disabled,
  onClick,
}: {
  /** The name of the wait for the forecast. */
  wait: string;
  name: string;
  pending: boolean;
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      aria-label={formatMsg("settings.security.macs.remove_aria", { name })}
      disabled={disabled}
      onClick={onClick}
      className="shrink-0 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
    >
      {pending ? <Spinner name={wait} idle={<Trash className="size-4" />} /> : <Trash className="size-4" />}
    </Button>
  );
}

const PAIRED_PHONES_KEY = "settings:paired-phones";
const readPhoneControlComputers = timedRead(PAIRED_PHONES_KEY, listPhoneControlComputers);

/** Start the read before the Security tab opens, so the list shows at once. */
export function prefetchPairedPhones(): void {
  void prefetchResource(PAIRED_PHONES_KEY, readPhoneControlComputers).catch(() => undefined);
}

/** How many cards each list last had. */
type Layout = { phones: number; computers: number };

function PhonesHeading() {
  return (
    <SettingsRow
      inline
      icon={DeviceMobile}
      label={msg("settings.security.phones.label")}
      description={msg("settings.security.phones.description")}
    >
      <span />
    </SettingsRow>
  );
}

function ComputersHeading() {
  return (
    <SettingsRow
      inline
      icon={Desktop}
      label={msg("settings.security.computers.label")}
      description={msg("settings.security.computers.description")}
    >
      <span />
    </SettingsRow>
  );
}

/** The bones of the cards of one list. */
function CardsSkeleton({ cards }: { cards: number }) {
  return (
    <SkeletonStatus>
      <div className="flex flex-col gap-2.5 ps-7">
        {Array.from({ length: cards }, (_, card) => (
          <div
            key={card}
            className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5"
          >
            <div className="min-w-0 flex-1">
              <p className="text-sm">
                <Skeleton width="35%" />
              </p>
              <p className="text-xs">
                <Skeleton width="60%" />
              </p>
            </div>
            <IconButtonBone />
          </div>
        ))}
      </div>
    </SkeletonStatus>
  );
}

/**
 * Settings > Security: the phones that can control a computer of this account, and these computers.
 * The pairing email sends the person here. It shows nothing while the server
 * knows no computer with phone control.
 */
export function PairedPhonesSection({ formatDate }: { formatDate: (iso: string) => string }) {
  const { data, failed, loading, reload } = useCachedResource(
    PAIRED_PHONES_KEY,
    readPhoneControlComputers,
  );
  const wait = useFirstLoadWait(PAIRED_PHONES_KEY, !data && !failed, failed);
  const last = useLayoutHint<Layout>(PAIRED_PHONES_KEY);
  React.useEffect(() => {
    if (!data) return;
    const phones = data.reduce((sum, computer) => sum + computer.phones.length, 0);
    rememberLayout(PAIRED_PHONES_KEY, { phones, computers: data.length } satisfies Layout);
  }, [data]);
  const [confirm, setConfirm] = React.useState<Removal | null>(null);
  const [removing, setRemoving] = React.useState<string | null>(null);

  async function remove({ phone, computer }: Removal) {
    setRemoving(phone?.id ?? computer.removal_id);
    try {
      await (phone ? removePairedPhone(phone.id) : removePhoneControlComputer(computer.removal_id));
      // Only the server knows if the computer confirmed it. The list can be newer than this render.
      reload();
      toast.success(msg(phone ? "settings.security.phones.removed" : "settings.security.macs.removed"));
      setConfirm(null);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.security.error")));
    } finally {
      setRemoving(null);
    }
  }

  // Most accounts have no phone control: they see no bones and no error for it.
  if (!data && last?.computers) {
    if (failed)
      return (
        <InlineErrorRow
          message={msg("settings.security.load_failed")}
          className="items-center py-2"
          action={
            <RetryIconButton label={msg("settings.retry")} onClick={reload} loading={loading} />
          }
        />
      );
    return (
      <LoadingArea wait={wait}>
        <div className="space-y-1">
          <PhonesHeading />
          {last.phones > 0 ? (
            <CardsSkeleton cards={last.phones} />
          ) : (
            <p className="ps-7 text-xs">
              <TextBone>{msg("settings.security.phones.empty")}</TextBone>
            </p>
          )}
          <ComputersHeading />
          <CardsSkeleton cards={last.computers} />
        </div>
      </LoadingArea>
    );
  }
  if (!data?.length) return null;

  return (
    <>
      <PhonesHeading />
      <PairedPhonesList
        computers={data}
        formatDate={formatDate}
        removing={removing}
        onRemove={setConfirm}
      />
      <ComputersHeading />
      <PhoneControlComputersList
        computers={data}
        formatDate={formatDate}
        removing={removing}
        onRemove={(computer) => setConfirm({ phone: null, computer })}
      />
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(open) => !open && setConfirm(null)}
        title={msg(
          confirm?.phone
            ? "settings.security.phones.confirm_title"
            : "settings.security.macs.confirm_title",
        )}
        description={
          confirm?.phone
            ? formatMsg("settings.security.phones.confirm_body", {
                name: confirm.phone.name,
                computer: confirm.computer.name,
              })
            : formatMsg("settings.security.computers.confirm_body", {
                name: confirm?.computer.name ?? "",
              })
        }
        confirmLabel={msg("settings.security.macs.remove")}
        cancelLabel={msg("settings.security.macs.cancel")}
        onConfirm={() => confirm && void remove(confirm)}
        variant="danger"
        pending={removing !== null}
      />
    </>
  );
}
