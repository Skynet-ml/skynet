"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { UsageSource, UsageSourceAccount, UsageSourcesApi } from "@/features/local-engine/types";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  ArrowCounterClockwise,
  ArrowsClockwise,
  Gauge,
  PencilSimple,
  Plus,
  Trash,
  type Icon,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { PairedFields } from "@/shared/ui/paired-may";
import { formatCount, RESET_RESULT_KEYS } from "../lib/cli-usage";
import { limitLabel, QuotaRow } from "./QuotaRow";
import { UsageSourceDialog } from "./UsageSourceDialog";

type Sources = readonly UsageSource[];
type ResetAnswer = Awaited<ReturnType<UsageSourcesApi["redeemReset"]>>;

const read = () => engineCall<Sources>("usageSources", "list");

function statusOf({ enabled, error, checkedAt }: UsageSource): string {
  if (!enabled) return msg("text_generators.off");
  if (error) return msg("localUsage.sources.failed");
  if (!checkedAt || Number.isNaN(Date.parse(checkedAt))) return msg("localUsage.sources.notRead");
  return msg("localUsage.sources.checked", { time: formatRelativeTime(checkedAt) });
}

function RowButton({
  icon: RowIcon,
  label,
  busy = false,
  disabled,
  onClick,
}: {
  icon: Icon;
  label: string;
  busy?: boolean;
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <TooltipButton tooltip={label}>
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        className="text-muted-foreground hover:text-foreground"
        aria-label={label}
        aria-busy={busy || undefined}
        disabled={disabled}
        onClick={onClick}
      >
        {busy ? (
          <Spinner name="usage-source-read" idle={<RowIcon aria-hidden />} />
        ) : (
          <RowIcon aria-hidden />
        )}
      </Button>
    </TooltipButton>
  );
}

/** One account of a source: the same bars as the limits of a CLI, and its resets. */
function SourceAccount({
  account,
  locale,
  disabled,
  onReset,
}: {
  account: UsageSourceAccount;
  locale: string;
  disabled: boolean;
  onReset: () => void;
}) {
  return (
    <li className="flex flex-col gap-3">
      <div className="flex items-center gap-2">
        <p className="min-w-0 flex-1 truncate text-sm" dir="auto">
          {[account.name, account.plan].filter(Boolean).join(" · ")}
        </p>
        {account.resetCredits > 0 && (
          <span className="shrink-0 text-xs text-muted-foreground">
            {msg("localUsage.reset.count", { count: formatCount(account.resetCredits, locale) })}
          </span>
        )}
        {account.nextCreditId && (
          <RowButton
            icon={ArrowCounterClockwise}
            label={`${msg("localUsage.reset.use")}: ${account.name}`}
            disabled={disabled}
            onClick={onReset}
          />
        )}
      </div>
      {account.unavailable ? (
        <p className="text-xs text-muted-foreground">{msg("localUsage.sources.noAnswer")}</p>
      ) : (
        account.limits.length === 0 && (
          <p className="text-xs text-muted-foreground">{msg("localUsage.sources.noLimits")}</p>
        )
      )}
      {account.limits.map(({ label, usedPercent, resetsAt }, index) =>
        usedPercent === null ? (
          <p key={index} className="text-sm">
            {limitLabel(label)}{" "}
            <span className="text-muted-foreground">{msg("localUsage.sources.unknownUse")}</span>
          </p>
        ) : (
          <QuotaRow
            key={index}
            label={limitLabel(label)}
            quota={{ name: label, used_percent: usedPercent, resets_at: resetsAt }}
            locale={locale}
          />
        ),
      )}
    </li>
  );
}

/**
 * Limits that no CLI on this computer gives: the user's own address, or a CLIProxyAPI hub. The
 * engine keeps them, so there is nothing without it.
 */
export function UsageSources() {
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);
  const [list, setList] = React.useState<Sources | null>(null);
  const [form, setForm] = React.useState<UsageSource | "new" | null>(null);
  const [removing, setRemoving] = React.useState<UsageSource | null>(null);
  const [resetting, setResetting] = React.useState<{
    source: string;
    account: UsageSourceAccount;
  } | null>(null);
  const [busy, setBusy] = React.useState<"read" | "change" | null>(null);
  React.useEffect(() => setList(data), [data]);
  if (!shown) return null;
  if (failed && !list)
    return (
      <InlineErrorRow
        message={msg("localUsage.sources.loadFailed")}
        action={
          <Button size="sm" variant="outline" disabled={refreshing} onClick={() => void reload()}>
            {msg("settings.retry")}
          </Button>
        }
      />
    );

  const locale = getActiveIntlLocale();
  const run = async (work: "read" | "change", request: Promise<Sources>) => {
    setBusy(work);
    try {
      setList(await request);
    } catch {
      toast.error(msg(work === "read" ? "localUsage.sources.loadFailed" : "settings.upkeep.save_failed"));
    }
    setBusy(null);
  };
  const reset = async (source: string, { id, name, nextCreditId }: UsageSourceAccount) => {
    setBusy("change");
    try {
      const { outcome, warning } = await engineCall<ResetAnswer>(
        "usageSources",
        "redeemReset",
        source,
        id,
        nextCreditId!,
      );
      const words = warning
        ? msg("localUsage.reset.limitsUnconfirmed", { cli: name })
        : msg(RESET_RESULT_KEYS[outcome], { cli: name });
      if (outcome === "reset" && !warning) toast.success(words);
      else toast.warn(words);
    } catch {
      toast.error(msg("localUsage.reset.failed", { cli: name }));
    }
    setResetting(null);
    // The reset is spent also when the answer got lost, so the old numbers must not stay.
    await run("read", engineCall<Sources>("usageSources", "refresh"));
  };

  const label = msg("localUsage.sources.title");
  const named = (action: string, source: UsageSource) => `${action}: ${source.name}`;
  return (
    <section className="flex flex-col">
      <SettingsRow inline icon={Gauge} label={label} description={msg("localUsage.sources.description")}>
        {list?.some((source) => source.enabled) && (
          <RowButton
            icon={ArrowsClockwise}
            label={msg("localUsage.sources.refresh")}
            busy={busy === "read"}
            disabled={busy !== null}
            onClick={() => void run("read", engineCall<Sources>("usageSources", "refresh"))}
          />
        )}
        <PairedFields call="POST /local/engine/v1/usageSources/save">
          <RowButton
            icon={Plus}
            label={msg("localUsage.sources.add")}
            disabled={!list || busy !== null}
            onClick={() => setForm("new")}
          />
        </PairedFields>
      </SettingsRow>
      {list && (
        <PairedFields call="POST /local/engine/v1/usageSources/save">
          <ul className="flex flex-col gap-4 pb-3 ps-7" aria-label={label}>
            {list.length === 0 && (
              <li className="py-1.5 text-xs text-muted-foreground">{msg("localUsage.sources.empty")}</li>
            )}
            {list.map((source) => (
              <li key={source.id} className="flex flex-col gap-3">
                <div className="flex min-h-11 flex-wrap items-center gap-x-3 text-sm">
                  <span className="flex min-w-0 flex-1 flex-col">
                    <span className="truncate font-medium" dir="auto">
                      {source.name}
                    </span>
                    <span
                      className={
                        source.enabled && source.error
                          ? "text-xs text-destructive"
                          : "text-xs text-muted-foreground"
                      }
                    >
                      {statusOf(source)}
                    </span>
                  </span>
                  <span className="flex shrink-0 items-center gap-1">
                    <RowButton
                      icon={PencilSimple}
                      label={named(msg("project_actions.edit"), source)}
                      disabled={busy !== null}
                      onClick={() => setForm(source)}
                    />
                    <RowButton
                      icon={Trash}
                      label={named(msg("settings.keys.remove"), source)}
                      disabled={busy !== null}
                      onClick={() => setRemoving(source)}
                    />
                    <Switch
                      className="ms-1"
                      checked={source.enabled}
                      disabled={busy !== null}
                      aria-label={source.name}
                      onCheckedChange={(on) =>
                        void run("change", engineCall<Sources>("usageSources", "setEnabled", source.id, on))
                      }
                    />
                  </span>
                </div>
                {source.accounts.length > 0 && (
                  <ul className="flex flex-col gap-4" aria-label={source.name}>
                    {source.accounts.map((account) => (
                      <SourceAccount
                        key={account.id}
                        account={account}
                        locale={locale}
                        disabled={busy !== null}
                        onReset={() => setResetting({ source: source.id, account })}
                      />
                    ))}
                  </ul>
                )}
                {source.unread.length > 0 && (
                  <p className="text-xs text-muted-foreground">
                    {msg("localUsage.sources.unread", { names: source.unread.join(", ") })}
                  </p>
                )}
              </li>
            ))}
          </ul>
        </PairedFields>
      )}
      {form && (
        <UsageSourceDialog
          source={form === "new" ? null : form}
          onClose={() => setForm(null)}
          onSaved={setList}
        />
      )}
      {removing && (
        <ConfirmDialog
          open
          variant="danger"
          title={msg("localUsage.sources.removeTitle", { name: removing.name })}
          description={msg("localUsage.sources.removeText")}
          confirmLabel={msg("settings.keys.remove")}
          cancelLabel={msg("settings.keys.cancel")}
          pending={busy !== null}
          pendingName="usage-source-remove"
          onConfirm={() =>
            void run("change", engineCall<Sources>("usageSources", "remove", removing.id)).then(() =>
              setRemoving(null),
            )
          }
          onOpenChange={(open) => !open && busy === null && setRemoving(null)}
        />
      )}
      {resetting && (
        <ConfirmDialog
          open
          title={msg("localUsage.reset.confirmTitle")}
          description={msg("localUsage.sources.resetBody", { name: resetting.account.name })}
          confirmLabel={msg("localUsage.reset.use")}
          cancelLabel={msg("localUsage.reset.keep")}
          pending={busy !== null}
          onConfirm={() => void reset(resetting.source, resetting.account)}
          onOpenChange={(open) => !open && busy === null && setResetting(null)}
        />
      )}
    </section>
  );
}
