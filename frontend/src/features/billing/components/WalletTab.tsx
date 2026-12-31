"use client";

import { AnimatedNumber } from "@/shared/ui/motion";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { EmptyState } from "@/shared/ui/empty-state";
import * as React from "react";
import { motion } from "motion/react";
import {
  ArrowSquareOut,
  ClockCounterClockwise,
  Coins,
  CreditCard,
  PencilSimple,
  Plus,
  Trash,
  UserCircle,
  Wallet,
} from "@/shared/ui/icons";
import { HIGHLIGHT_TRANSITION } from "@/shared/ui/motion";
// The bare package, not shared/ui/skeleton: the root layout already loads the bone
// styles and theme, and the stylesheet import would break the node tests that load this file.
import Skeleton from "react-loading-skeleton";
import { BusyLabel, Spinner } from "@/shared/ui/spinner";
import { toast } from "react-toastify";
import { useLayoutHint, useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { track, TelemetryEvent } from "@/shared/lib/telemetry";
import { moveByArrowKeys } from "@/shared/lib/radio-navigation";
import { cn } from "@/shared/lib/utils";
import { useLocale } from "@/shared/providers";
import {
  SETTINGS_DESCRIPTION_CLASS,
  SETTINGS_ICON_CLASS,
  SETTINGS_TITLE_CLASS,
  SettingsHeading,
  SettingsRow,
} from "@/shared/ui/settings-row";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { StatusPill } from "@/shared/ui/status-badge";
import { Badge } from "@/shared/ui/primitives/badge";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { FieldMessage } from "@/shared/ui/field-error";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { TOUCH_FIELD } from "@/shared/ui/touch";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import {
  ApiError,
  createBillingPortalSession,
  createCheckoutSession,
  createEmbeddedCheckout,
  getBillingProfile,
  getBillingTransactions,
  removePaymentMethod,
  updatePaymentMethod,
  type BillingAddressResponse,
  type BillingProfileResponse,
  type BillingTransaction,
  type BillingTransactionsResponse,
} from "@/shared/lib/api";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { hostedAppUrl } from "@/shared/lib/share-link";
import { onLinkChange } from "@/shared/hooks/use-linked-account";
import { timedRead } from "@/shared/hooks/use-first-load-wait";
import { useWait } from "@/shared/hooks/use-wait";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { LinkAccountPrompt } from "./LinkAccountPrompt";
import { EmbeddedCheckoutDialog, type EmbeddedCheckoutSession } from "./EmbeddedCheckoutDialog";
import { LINK_NEEDED_KEY, useBalance } from "../providers/balance-provider";
import {
  TOP_UP_PACKS,
  CUSTOM_CENTS_MAX,
  CUSTOM_CENTS_MIN,
  formatCentsUsd,
  formatResetDate,
  type TopUpPack,
} from "../lib/wallet";

const TRANSACTION_STATUS_LABEL: Record<BillingTransaction["status"], MessageKey> = {
  paid: "billing.transactions.status.paid",
  processing: "billing.transactions.status.processing",
  refunded: "billing.transactions.status.refunded",
  partially_refunded: "billing.transactions.status.partially_refunded",
  disputed: "billing.transactions.status.disputed",
};

/** Whole-dollar USD (no cents) for the pack prices — "$20", not "$20.00". */
function formatUsdWhole(usd: number, locale: string): string {
  return new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  }).format(usd);
}

/** Keep financial mutations on the hosted web session, outside the Mac link token's scope. */
function openWebBilling() {
  const url = hostedAppUrl("/?settings=billing");
  if (url) window.open(url, "_blank", "noopener,noreferrer");
  else toast.error(msg("billing.portal.error"));
}

/**
 * Inline top-up — one pill control holding the pack segments, a
 * free-type custom amount, and the buy action, all in the segmented-control
 * style. Lives directly in the wallet tab now that the standalone /upgrade
 * page is gone: a prepaid balance is the only plan, so buying is a settings
 * row, not a pricing page.
 */
function AddFundsControls() {
  const { locale } = useLocale();
  const [selection, setSelection] = React.useState<string>(
    () => (TOP_UP_PACKS.find((p) => p.popular) ?? TOP_UP_PACKS[0]!).id,
  );
  const [customDraft, setCustomDraft] = React.useState("");
  const [buying, setBuying] = React.useState(false);
  const [checkout, setCheckout] = React.useState<EmbeddedCheckoutSession | null>(null);
  const { shown, shownWallet: wallet, beginSync } = useBalance();
  const wasUnlinked = useLayoutHint<boolean>(LINK_NEEDED_KEY) === true;
  const onPaid = React.useCallback(() => {
    setCheckout(null);
    toast.success(msg("billing.upgrade.success_toast"));
    beginSync();
  }, [beginSync]);

  // The form stays up when the wallet read drops out (a failed refocus read in the Mac app),
  // so a card in progress is not destroyed.
  const dialog = checkout && (
    <EmbeddedCheckoutDialog
      session={checkout}
      onClose={(failed) => {
        setCheckout(null);
        // A payment can finish after the form closes, and its webhook lands seconds later, so poll.
        // A form that never loaded took no payment.
        if (!failed) beginSync();
      }}
      onComplete={onPaid}
    />
  );

  if (!wallet) {
    if (dialog) return dialog;
    if (!shown.loading || wasUnlinked) return null;
    return (
      <SettingsRow wide icon={Coins} label={msg("billing.action.add_funds")}>
        <Skeleton
          borderRadius={0}
          className="block h-[48px] lg:h-7 any-pointer-coarse:h-[48px]"
          containerClassName="block w-full leading-none sm:w-72"
        />
      </SettingsRow>
    );
  }

  const pack: TopUpPack | undefined = TOP_UP_PACKS.find((p) => p.id === selection);
  // The custom field is typed in whole dollars; the checkout API is denominated
  // in cents.
  const customCents = Number(customDraft || "0") * 100;
  const customValid = customCents >= CUSTOM_CENTS_MIN && customCents <= CUSTOM_CENTS_MAX;

  const onBuy = async () => {
    setBuying(true);
    track(TelemetryEvent.CheckoutStarted, {
      pack_id: pack ? pack.id : "custom",
      cents: pack ? pack.cents : customCents,
    });
    const purchase = pack ? { packId: pack.id } : { cents: customCents };
    try {
      // The desktop app has no Stripe return page, so it shows the card form in place.
      if (isLocalMode()) {
        const { client_secret, publishable_key } = await createEmbeddedCheckout(purchase);
        setBuying(false);
        setCheckout({ clientSecret: client_secret, publishableKey: publishable_key });
        return;
      }
      const { url } = await createCheckoutSession(purchase);
      window.location.assign(url);
    } catch (error) {
      setBuying(false);
      // A hosted API without the in-app form (no route, or no Stripe publishable key) still sells on the web.
      // Other 503s mean the hosted API is out of reach, so the web page would fail too.
      const noForm =
        error instanceof ApiError &&
        (error.status === 404 || (error.status === 503 && error.code === "billing.not_configured"));
      if (isLocalMode() && noForm) {
        openWebBilling();
        return;
      }
      toast.error(msg("billing.checkout.error"));
    }
  };

  const customActive = pack === undefined;
  return (
    <SettingsRow
      wide
      icon={Coins}
      label={msg("billing.action.add_funds")}
      description={
        customActive && customDraft && !customValid
          ? formatMsg("billing.plans.topup.custom_range", {
              p1: formatUsdWhole(CUSTOM_CENTS_MIN / 100, locale),
              p2: formatUsdWhole(CUSTOM_CENTS_MAX / 100, locale),
            })
          : undefined
      }
    >
      <div
        role="radiogroup"
        aria-label={msg("billing.plans.topup.pack_aria")}
        onKeyDown={moveByArrowKeys}
        className="relative flex w-full max-w-full flex-wrap items-center gap-0.5 rounded-[calc(var(--radius-soft)+0.125rem)] bg-muted p-0.5 sm:w-auto sm:flex-nowrap [&>[role=radio]]:min-h-[24px] [&>[role=radio]:focus-visible]:ring-ring"
      >
        {TOP_UP_PACKS.map((p, index) => {
          const active = p.id === selection;
          return (
            <button
              key={p.id}
              type="button"
              role="radio"
              aria-checked={active}
              // With a custom amount no pack is chosen, so the first one takes Tab.
              tabIndex={active || (customActive && index === 0) ? 0 : -1}
              onClick={() => setSelection(p.id)}
              className={cn(
                "relative rounded-soft px-2.5 py-1 text-xs font-medium tabular-nums press duration-200 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45",
                active ? "text-foreground" : "text-foreground/70 hover:text-foreground",
              )}
            >
              {/* Shared-layout pill slides between segments instead of the selected
                background snapping — mirrors the runs-source segmented control. */}
              {active && (
                <motion.span
                  layoutId="credit-pack-pill"
                  className="absolute inset-0 rounded-soft bg-background"
                  transition={HIGHLIGHT_TRANSITION}
                  aria-hidden="true"
                />
              )}
              <span className="relative z-10">
                {formatUsdWhole(p.usd, locale)}
              </span>
            </button>
          );
        })}
        {/* Custom amount is a fourth, free-type segment: focusing or typing makes
          it the active selection and the pill slides behind it. */}
        <span className="relative">
          {customActive && (
            <motion.span
              layoutId="credit-pack-pill"
              className="absolute inset-0 rounded-soft bg-background"
              transition={HIGHLIGHT_TRANSITION}
              aria-hidden="true"
            />
          )}
          <input
            value={customDraft}
            onChange={(event) => {
              setCustomDraft(event.target.value.replace(/\D/g, ""));
              setSelection("custom");
            }}
            onFocus={() => setSelection("custom")}
            inputMode="numeric"
            maxLength={4}
            dir="ltr"
            placeholder={msg("billing.plans.topup.custom")}
            aria-label={msg("billing.plans.topup.custom_amount_aria")}
            className={cn(
              "relative z-10 h-[44px] w-16 max-md:w-24 rounded-soft bg-transparent px-2.5 py-1 text-center text-xs font-medium tabular-nums outline-none transition-colors duration-200 placeholder:font-normal placeholder:text-muted-foreground/90 lg:h-auto [@media(hover:none)_and_(pointer:coarse)]:h-[44px] focus-visible:ring-2 focus-visible:ring-ring",
              customActive ? "text-foreground" : "text-foreground/60",
            )}
          />
        </span>
        <span
          aria-hidden="true"
          className="mx-0.5 hidden h-4 w-px shrink-0 bg-border/70 sm:block"
        />
        <Button
          size="sm"
          onClick={onBuy}
          data-telemetry="wallet-buy-credits"
          data-own-size
          disabled={buying || (!pack && !customValid)}
          className="h-[44px] rounded-md px-2.5 text-[0.6875rem] font-semibold sm:h-6 [@media(hover:none)_and_(pointer:coarse)]:h-[44px] [&_svg:not([class*='size-'])]:size-3"
        >
          {buying ? (
            <Spinner name="wallet-top-up" idle={<Coins aria-hidden="true" />} />
          ) : (
            <Coins aria-hidden="true" />
          )}
          {msg("billing.upgrade.buy")}
        </Button>
      </div>
      {dialog}
    </SettingsRow>
  );
}

/** Collapse a Stripe billing address into a compact, locale-safe display line. */
function formatAddress(address: BillingAddressResponse): string {
  return [
    address.line1,
    address.line2,
    [address.city, address.state, address.postal_code].filter(Boolean).join(" "),
    address.country,
  ]
    .filter(Boolean)
    .join(", ");
}

/** Format a Stripe minor-unit amount in its declared currency. */
function formatTransactionAmount(amount: number, currency: string, locale: string): string {
  try {
    return new Intl.NumberFormat(locale, {
      style: "currency",
      currency: currency.toUpperCase(),
    }).format(amount / 100);
  } catch {
    return `${(amount / 100).toFixed(2)} ${currency.toUpperCase()}`;
  }
}

const TRANSACTIONS_KEY = "billing:transactions";
const PAYMENT_METHODS_KEY = "billing:payment-methods";
const PROFILE_KEY = "billing:profile";

const readTransactions = timedRead(TRANSACTIONS_KEY, () => getBillingTransactions());
const readProfile = timedRead(PROFILE_KEY, () => getBillingProfile());

// One row of either list: two text lines, or the icon button beside them, and the padding.
const LIST_ROW_PX = 62;

/** `IconButtonBone` of shared/ui/skeleton, which this file cannot import (see the import above). */
function IconButtonSpace() {
  return (
    <span className="flex size-8 shrink-0 items-center justify-center any-pointer-coarse:size-[44px]">
      <Skeleton width={16} height={16} borderRadius={0} containerClassName="leading-none" />
    </span>
  );
}

function EmptyIconBone() {
  return <Skeleton width={24} height={24} borderRadius={0} containerClassName="leading-none" />;
}

/** The place of a list that was empty last time: bones, not its text, because it can have rows now. */
function EmptyListSkeleton({ className }: { className: string }) {
  return (
    <div aria-hidden="true" className={className}>
      <EmptyState variant="list" icon={EmptyIconBone} title={<Skeleton width="10rem" />} />
    </div>
  );
}

/** The purchase list while it loads: bones in the shape of a purchase row. */
function TransactionsSkeleton() {
  const rows = useSkeletonRows(TRANSACTIONS_KEY, LIST_ROW_PX, 3);
  return (
    <div role="status">
      <span className="sr-only">{msg("share.loading")}</span>
      {rows === 0 ? (
        <EmptyListSkeleton className="border-y border-border/40" />
      ) : (
        <ul aria-hidden="true" className="divide-y divide-border/40 border-y border-border/40">
          {Array.from({ length: rows }, (_, row) => (
            <li key={row} className="flex flex-wrap items-center gap-3 py-3">
              <Skeleton width={16} height={16} borderRadius={0} />
              <div className="flex min-w-36 flex-1 flex-col gap-0.5">
                <Skeleton width="40%" height={14} containerClassName="flex h-5 items-center" />
                <Skeleton width="25%" height={12} containerClassName="flex h-4 items-center" />
              </div>
              <div className="ms-11 flex w-[calc(100%_-_2.75rem)] min-w-0 items-center gap-2 sm:ms-auto sm:w-auto sm:shrink-0">
                <Skeleton width={56} height={18} borderRadius={0} />
                <Skeleton width={48} height={14} containerClassName="ms-auto" />
                <IconButtonSpace />
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

type FirstLoad = "loading" | "ready" | "failed";

/** Tell the tab how the first read of one section goes: the tab shows one loader for all. */
function useReportLoad(onLoad: (state: FirstLoad) => void, hasData: boolean, failed: boolean) {
  const state = failed ? "failed" : hasData ? "ready" : "loading";
  React.useEffect(() => onLoad(state), [onLoad, state]);
}

/** Render Stripe purchase history within the billing settings tab. */
function TransactionHistory({ onLoad }: { onLoad: (state: FirstLoad) => void }) {
  const { locale } = useLocale();
  const [data, setData] = React.useState<BillingTransactionsResponse | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [failed, setFailed] = React.useState(false);
  const requestId = React.useRef(0);
  useRememberedCount(TRANSACTIONS_KEY, data && !failed ? data.entries.length : null);
  useReportLoad(onLoad, data !== null, failed);

  const load = React.useCallback(() => {
    const id = ++requestId.current;
    setLoading(true);
    setFailed(false);
    readTransactions()
      .then((result) => { if (id === requestId.current) setData(result); })
      .catch(() => { if (id === requestId.current) setFailed(true); })
      .finally(() => { if (id === requestId.current) setLoading(false); });
  }, []);

  React.useEffect(() => {
    load();
    return () => { requestId.current += 1; };
  }, [load]);

  React.useEffect(() => onLinkChange(() => {
    setData(null);
    load();
  }), [load]);

  React.useEffect(() => {
    if (!isLocalMode()) return;
    window.addEventListener("focus", load);
    return () => window.removeEventListener("focus", load);
  }, [load]);

  return (
    <section
      className="flex flex-col gap-2 border-t border-border/40 pt-5"
      aria-labelledby="transaction-history-heading"
    >
      <div className="flex items-center justify-between gap-3">
        <SettingsHeading id="transaction-history-heading" icon={ClockCounterClockwise}>
          {msg("billing.transactions.title")}
        </SettingsHeading>
        {loading && data != null && (
          // The list stays in view during this refresh, so a short one shows no mark.
          <Spinner
            name="billing-transactions-refresh"
            idle={null}
            size="sm"
            className="text-muted-foreground"
          />
        )}
      </div>
      {failed ? (
        <div className="flex items-center justify-between gap-3 border-y border-border/40 py-3">
          <span className="text-xs text-muted-foreground">
            {msg("billing.transactions.load_error")}
          </span>
          <RetryIconButton label={msg("billing.wallet.retry")} onClick={load} />
        </div>
      ) : data == null ? (
        <TransactionsSkeleton />
      ) : data.entries.length === 0 ? (
        <EmptyState
          variant="list"
          icon={CreditCard}
          title={
            data.available
              ? msg("billing.transactions.empty")
              : msg("billing.transactions.unavailable")
          }
          className="border-y border-border/40"
        />
      ) : (
        <ul className="divide-y divide-border/40 border-y border-border/40">
          {data.entries.map((transaction) => {
            const statusTone =
              transaction.status === "paid"
                ? "success"
                : transaction.status === "processing"
                  ? "running"
                  : "failed";
            return (
              <li key={transaction.id} className="flex flex-wrap items-center gap-3 py-3">
                <CreditCard className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                <span className="flex min-w-36 flex-1 flex-col gap-0.5">
                  <span className="text-sm font-medium text-foreground">
                    {transaction.cents == null
                      ? msg("billing.transactions.purchase")
                      : formatMsg("billing.transactions.balance", {
                          p1: formatCentsUsd(transaction.cents, locale),
                        })}
                  </span>
                  <span className="text-xs text-muted-foreground">
                    {formatResetDate(transaction.at, locale)}
                  </span>
                </span>
                <span className="ms-11 flex w-[calc(100%_-_2.75rem)] min-w-0 items-center gap-2 sm:ms-auto sm:w-auto sm:shrink-0">
                  <StatusPill tone={statusTone}>
                    {msg(TRANSACTION_STATUS_LABEL[transaction.status])}
                  </StatusPill>
                  <span className="ms-auto text-sm font-semibold tabular-nums text-foreground">
                    {formatTransactionAmount(transaction.amount, transaction.currency, locale)}
                  </span>
                  {transaction.document_url ? (
                    <Button
                      asChild
                      variant="ghost"
                      size="icon-sm"
                      className="text-muted-foreground hover:text-foreground"
                      aria-label={msg("billing.transactions.receipt")}
                    >
                      <a href={transaction.document_url} target="_blank" rel="noreferrer">
                        <ArrowSquareOut
                          className="size-4 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5"
                          aria-hidden="true"
                        />
                      </a>
                    </Button>
                  ) : (
                    // The receipt's place stays, so every amount ends on one line.
                    <span
                      aria-hidden="true"
                      className="w-8 shrink-0 any-pointer-coarse:w-[44px]"
                    />
                  )}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

type PaymentMethod = BillingProfileResponse["payment_methods"][number];

/** "Visa •••• 4242" — the label a payment method goes by in dialogs. */
function paymentMethodLabel(method: PaymentMethod): string {
  const name = method.brand
    ? method.brand.charAt(0).toUpperCase() + method.brand.slice(1)
    : method.type.replaceAll("_", " ");
  return method.last4 ? `${name} •••• ${method.last4}` : name;
}

/** Edit a saved card's holder name and expiry, or make it the default. */
function EditPaymentMethodDialog({
  method,
  onClose,
  onSaved,
}: {
  method: PaymentMethod | null;
  onClose: () => void;
  onSaved: (profile: BillingProfileResponse) => void;
}) {
  const [holderName, setHolderName] = React.useState("");
  const [month, setMonth] = React.useState("");
  const [year, setYear] = React.useState("");
  // The expiry shows its error when the user leaves the field or presses Enter, not at each key.
  const [typing, setTyping] = React.useState(false);
  const [makeDefault, setMakeDefault] = React.useState(false);
  const [busy, setBusy] = React.useState(false);

  React.useEffect(() => {
    if (method == null) return;
    setHolderName(method.holder_name ?? "");
    setMonth(method.exp_month != null ? String(method.exp_month) : "");
    setYear(method.exp_year != null ? String(method.exp_year) : "");
    setTyping(false);
    setMakeDefault(false);
    setBusy(false);
  }, [method]);

  if (method == null) return null;

  const isCard = method.type === "card";
  const monthNumber = Number(month);
  const yearNumber = Number(year);
  const thisYear = new Date().getFullYear();
  const expiryValid =
    !isCard ||
    (Number.isInteger(monthNumber) &&
      monthNumber >= 1 &&
      monthNumber <= 12 &&
      Number.isInteger(yearNumber) &&
      yearNumber >= thisYear &&
      yearNumber <= thisYear + 30);
  const showExpiryError = !expiryValid && !typing;

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (method == null || !expiryValid) return;
    const changes: Parameters<typeof updatePaymentMethod>[1] = {};
    if (holderName.trim() !== (method.holder_name ?? "")) changes.holder_name = holderName.trim();
    if (isCard && (monthNumber !== method.exp_month || yearNumber !== method.exp_year)) {
      changes.exp_month = monthNumber;
      changes.exp_year = yearNumber;
    }
    if (makeDefault) changes.make_default = true;
    if (Object.keys(changes).length === 0) {
      onClose();
      return;
    }
    setBusy(true);
    try {
      onSaved(await updatePaymentMethod(method.id, changes));
      toast.success(msg("billing.payment_methods.updated"));
      onClose();
    } catch {
      setBusy(false);
      toast.error(msg("billing.payment_methods.update_error"));
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent
        data-settings-text-buttons
        className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md"
      >
        <DialogTitleRow
          title={msg("billing.payment_methods.edit_title")}
          description={<span dir="ltr">{paymentMethodLabel(method)}</span>}
        />
        <form onSubmit={save} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="payment-method-holder" className="text-xs text-muted-foreground">
              {msg("billing.payment_methods.holder_name")}
            </Label>
            <Input
              id="payment-method-holder"
              value={holderName}
              onChange={(e) => setHolderName(e.target.value)}
              maxLength={200}
              autoComplete="cc-name"
              dir="auto"
              className={TOUCH_FIELD}
            />
          </div>
          {isCard && (
            <div className="grid grid-cols-2 gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="payment-method-month" className="text-xs text-muted-foreground">
                  {msg("billing.payment_methods.expiry_month")}
                </Label>
                <Input
                  id="payment-method-month"
                  value={month}
                  onChange={(e) => {
                    setMonth(e.target.value.replace(/\D/g, "").slice(0, 2));
                    setTyping(true);
                  }}
                  onBlur={() => setTyping(false)}
                  onKeyDown={(e) => e.key === "Enter" && setTyping(false)}
                  placeholder="MM"
                  inputMode="numeric"
                  autoComplete="cc-exp-month"
                  dir="ltr"
                  aria-invalid={showExpiryError || undefined}
                  aria-describedby={showExpiryError ? "payment-method-expiry-error" : undefined}
                  className={cn(TOUCH_FIELD, "text-left")}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="payment-method-year" className="text-xs text-muted-foreground">
                  {msg("billing.payment_methods.expiry_year")}
                </Label>
                <Input
                  id="payment-method-year"
                  value={year}
                  onChange={(e) => {
                    setYear(e.target.value.replace(/\D/g, "").slice(0, 4));
                    setTyping(true);
                  }}
                  onBlur={() => setTyping(false)}
                  onKeyDown={(e) => e.key === "Enter" && setTyping(false)}
                  placeholder="YYYY"
                  inputMode="numeric"
                  autoComplete="cc-exp-year"
                  dir="ltr"
                  aria-invalid={showExpiryError || undefined}
                  aria-describedby={showExpiryError ? "payment-method-expiry-error" : undefined}
                  className={cn(TOUCH_FIELD, "text-left")}
                />
              </div>
              <FieldMessage
                id="payment-method-expiry-error"
                message={
                  showExpiryError
                    ? formatMsg("billing.payment_methods.expiry_invalid", {
                        from: thisYear,
                        to: thisYear + 30,
                      })
                    : null
                }
                className="col-span-2 -mt-1.5"
              />
            </div>
          )}
          {!method.is_default && (
            <div className="flex items-center justify-between gap-3">
              <Label htmlFor="payment-method-default" className="text-sm text-foreground">
                {msg("billing.payment_methods.make_default")}
              </Label>
              <Switch
                id="payment-method-default"
                checked={makeDefault}
                onCheckedChange={setMakeDefault}
              />
            </div>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
              {msg("billing.payment_methods.cancel")}
            </Button>
            <Button type="submit" disabled={busy || !expiryValid} aria-busy={busy || undefined}>
              <BusyLabel busy={busy} name="payment-method-save">
                {msg("billing.payment_methods.save")}
              </BusyLabel>
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Confirm, then detach, a saved payment method. */
function RemovePaymentMethodDialog({
  method,
  onClose,
  onRemoved,
}: {
  method: PaymentMethod | null;
  onClose: () => void;
  onRemoved: (profile: BillingProfileResponse) => void;
}) {
  const [busy, setBusy] = React.useState(false);

  React.useEffect(() => {
    setBusy(false);
  }, [method]);

  async function remove() {
    if (method == null) return;
    setBusy(true);
    try {
      onRemoved(await removePaymentMethod(method.id));
      toast.success(msg("billing.payment_methods.removed"));
      onClose();
    } catch {
      setBusy(false);
      toast.error(msg("billing.payment_methods.remove_error"));
    }
  }

  return (
    <Dialog open={method != null} onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent
        data-settings-text-buttons
        className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md"
      >
        <DialogTitleRow
          title={msg("billing.payment_methods.remove_title")}
          description={
            method &&
            formatMsg("billing.payment_methods.remove_hint", { p1: paymentMethodLabel(method) })
          }
        />
        <DialogFooter>
          <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
            {msg("billing.payment_methods.cancel")}
          </Button>
          <Button
            type="button"
            variant="destructive"
            disabled={busy}
            aria-busy={busy || undefined}
            onClick={() => void remove()}
          >
            <BusyLabel busy={busy} name="payment-method-remove">
              {msg("billing.payment_methods.remove")}
            </BusyLabel>
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** The billing details while they load: bones for the profile rows and the payment methods. */
function BillingDetailsSkeleton() {
  const methods = useSkeletonRows(PAYMENT_METHODS_KEY, LIST_ROW_PX, 1);
  return (
    <div role="status" className="border-t border-border/40 pt-5">
      <span className="sr-only">{msg("share.loading")}</span>
      <div aria-hidden="true" className="flex flex-col gap-6">
        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between gap-3">
            <SettingsHeading icon={UserCircle}>{msg("billing.profile.title")}</SettingsHeading>
            <IconButtonSpace />
          </div>
          <div className="divide-y divide-border/40 border-y border-border/40">
            {(
              [
                "billing.profile.email",
                "billing.profile.name",
                "billing.profile.address",
                "billing.profile.phone",
              ] as const
            ).map((label) => (
              <div
                key={label}
                className="grid grid-cols-1 gap-1 py-2.5 ps-7 text-xs sm:grid-cols-[minmax(7rem,0.4fr)_1fr] sm:gap-4"
              >
                <span className="text-muted-foreground">{msg(label)}</span>
                <Skeleton width="45%" height={12} containerClassName="flex h-4 items-center" />
              </div>
            ))}
          </div>
        </div>
        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between gap-3">
            <SettingsHeading icon={CreditCard}>
              {msg("billing.payment_methods.title")}
            </SettingsHeading>
            <IconButtonSpace />
          </div>
          {methods === 0 ? (
            <EmptyListSkeleton className="border-t border-border/40" />
          ) : (
            <div className="divide-y divide-border/40 border-t border-border/40">
              {Array.from({ length: methods }, (_, row) => (
                <div key={row} className="flex items-center gap-3 py-3">
                  <Skeleton width={16} height={16} borderRadius={0} />
                  <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                    <Skeleton width="35%" height={14} containerClassName="flex h-5 items-center" />
                    <Skeleton width="25%" height={12} containerClassName="flex h-4 items-center" />
                  </div>
                  <span className="flex shrink-0 items-center gap-0.5">
                    <IconButtonSpace />
                    <IconButtonSpace />
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

/** Stripe-backed billing identity and masked saved payment methods. */
function BillingDetails({ onLoad }: { onLoad: (state: FirstLoad) => void }) {
  const [profile, setProfile] = React.useState<BillingProfileResponse | null>(null);
  useRememberedCount(PAYMENT_METHODS_KEY, profile ? profile.payment_methods.length : null);
  const [loadError, setLoadError] = React.useState(false);
  useReportLoad(onLoad, profile !== null, loadError);
  const [portalFlow, setPortalFlow] = React.useState<"manage" | "payment_method" | null>(null);
  const [editing, setEditing] = React.useState<PaymentMethod | null>(null);
  const [removing, setRemoving] = React.useState<PaymentMethod | null>(null);
  const requestId = React.useRef(0);

  const loadProfile = React.useCallback(() => {
    const id = ++requestId.current;
    setLoadError(false);
    readProfile()
      .then((result) => { if (id === requestId.current) setProfile(result); })
      .catch(() => { if (id === requestId.current) setLoadError(true); });
  }, []);

  React.useEffect(() => {
    loadProfile();
    return () => { requestId.current += 1; };
  }, [loadProfile]);

  React.useEffect(() => onLinkChange(() => {
    setProfile(null);
    loadProfile();
  }), [loadProfile]);

  React.useEffect(() => {
    if (!isLocalMode()) return;
    window.addEventListener("focus", loadProfile);
    return () => window.removeEventListener("focus", loadProfile);
  }, [loadProfile]);

  const openPortal = React.useCallback(async (flow: "manage" | "payment_method") => {
    if (isLocalMode()) return openWebBilling();
    setPortalFlow(flow);
    try {
      const { url } = await createBillingPortalSession(flow);
      window.location.assign(url);
    } catch {
      setPortalFlow(null);
      toast.error(msg("billing.portal.error"));
    }
  }, []);

  if (loadError) {
    return (
      <div className="flex items-center justify-between gap-3 border-t border-border/40 pt-4">
        <span className="text-xs text-muted-foreground">{msg("billing.profile.load_error")}</span>
        <RetryIconButton label={msg("billing.wallet.retry")} onClick={loadProfile} />
      </div>
    );
  }

  if (profile == null) return <BillingDetailsSkeleton />;

  const address = formatAddress(profile.address);
  const unavailable = !profile.available;

  return (
    <div className="flex flex-col gap-6 border-t border-border/40 pt-5">
      <section className="flex flex-col gap-2" aria-labelledby="billing-profile-heading">
        <div className="flex items-center justify-between gap-3">
          <SettingsHeading id="billing-profile-heading" icon={UserCircle}>
            {msg("billing.profile.title")}
          </SettingsHeading>
          <Button
            variant="ghost"
            size="icon-sm"
            disabled={unavailable || portalFlow !== null}
            onClick={() => void openPortal("manage")}
            className="text-muted-foreground hover:text-foreground"
            aria-label={msg("billing.profile.edit")}
          >
            {portalFlow === "manage" ? (
              <Spinner
                name="billing-portal-manage"
                idle={<PencilSimple className="size-4" aria-hidden="true" />}
              />
            ) : (
              <PencilSimple className="size-4" aria-hidden="true" />
            )}
          </Button>
        </div>
        <dl className="divide-y divide-border/40 border-y border-border/40">
          {[
            [msg("billing.profile.email"), profile.email],
            [msg("billing.profile.name"), profile.name],
            [msg("billing.profile.address"), address],
            [msg("billing.profile.phone"), profile.phone],
          ].map(([label, value]) => (
            <div
              key={label}
              className="grid grid-cols-1 gap-1 py-2.5 ps-7 text-xs sm:grid-cols-[minmax(7rem,0.4fr)_1fr] sm:gap-4"
            >
              <dt className="text-muted-foreground">{label}</dt>
              <dd className="min-w-0 break-words text-foreground">
                <bdi>{value || msg("billing.profile.empty")}</bdi>
              </dd>
            </div>
          ))}
        </dl>
      </section>

      {/* The purchases below start with a line, so this list ends with none. */}
      <section
        className="flex flex-col gap-2 [&>ul]:border-b-0"
        aria-labelledby="payment-methods-heading"
      >
        <div className="flex items-center justify-between gap-3">
          <SettingsHeading id="payment-methods-heading" icon={CreditCard}>
            {msg("billing.payment_methods.title")}
          </SettingsHeading>
          <Button
            variant="ghost"
            size="icon-sm"
            disabled={unavailable || portalFlow !== null}
            onClick={() => void openPortal("payment_method")}
            className="text-muted-foreground hover:text-foreground"
            aria-label={msg("billing.payment_methods.add")}
          >
            {portalFlow === "payment_method" ? (
              <Spinner
                name="billing-portal-payment-method"
                idle={<Plus className="size-4" aria-hidden="true" />}
              />
            ) : (
              <Plus className="size-4" aria-hidden="true" />
            )}
          </Button>
        </div>
        {profile.payment_methods.length === 0 ? (
          <EmptyState
            variant="list"
            icon={CreditCard}
            title={
              unavailable
                ? msg("billing.profile.unavailable")
                : msg("billing.payment_methods.empty")
            }
            className="border-t border-border/40"
          />
        ) : (
          <RowList className="divide-y divide-border/40 border-y border-border/40">
            {profile.payment_methods.map((method) => (
              <RemovableRow key={method.id} className="flex items-center gap-3 py-3">
                <CreditCard className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                  <span className="flex flex-wrap items-center gap-2 text-sm font-medium text-foreground">
                    <span className="capitalize">
                      {method.brand || method.type.replaceAll("_", " ")}
                    </span>
                    {method.last4 && <span dir="ltr">•••• {method.last4}</span>}
                    {method.is_default && (
                      <Badge variant="secondary" size="sm">
                        {msg("billing.payment_methods.default")}
                      </Badge>
                    )}
                  </span>
                  {method.exp_month != null && method.exp_year != null && (
                    <span className="text-xs text-muted-foreground">
                      {formatMsg("billing.payment_methods.expires", {
                        p1: `${String(method.exp_month).padStart(2, "0")}/${String(method.exp_year).slice(-2)}`,
                      })}
                    </span>
                  )}
                </span>
                <span className="flex shrink-0 items-center gap-0.5">
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    disabled={unavailable}
                    onClick={() => isLocalMode() ? openWebBilling() : setEditing(method)}
                    className="text-muted-foreground hover:text-foreground"
                    aria-label={`${msg("billing.payment_methods.edit")} ${paymentMethodLabel(method)}`}
                  >
                    <PencilSimple className="size-4" aria-hidden="true" />
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    disabled={unavailable}
                    onClick={() => isLocalMode() ? openWebBilling() : setRemoving(method)}
                    className="text-muted-foreground hover:text-destructive"
                    aria-label={`${msg("billing.payment_methods.remove")} ${paymentMethodLabel(method)}`}
                  >
                    <Trash className="size-4" aria-hidden="true" />
                  </Button>
                </span>
              </RemovableRow>
            ))}
          </RowList>
        )}
      </section>
      <EditPaymentMethodDialog
        method={editing}
        onClose={() => setEditing(null)}
        onSaved={setProfile}
      />
      <RemovePaymentMethodDialog
        method={removing}
        onClose={() => setRemoving(null)}
        onRemoved={setProfile}
      />
    </div>
  );
}

/**
 * Wallet — the `billing` settings tab.
 *
 * A calm, left-aligned balance block (not a centered hero metric) and the
 * add-funds row. Billing details, payment methods, and transaction history
 * follow below. Balances are stored in cents and read in dollars.
 */
export function WalletTab() {
  const { shown, syncing, syncStartedAt, syncLanded, loading, loadError, refresh } = useBalance();
  const { totalCents, status, available, linkNeeded } = shown;
  const { locale } = useLocale();
  const wait = useWait({
    key: "billing-sync",
    active: syncing,
    startedAt: syncStartedAt,
    failed: !syncLanded,
  });
  const [details, setDetails] = React.useState<FirstLoad>("loading");
  const [history, setHistory] = React.useState<FirstLoad>("loading");
  const firstWait = useWait({
    key: "first-load:billing",
    active: (shown.loading && !available) || details === "loading" || history === "loading",
    failed: !available || details === "failed" || history === "failed",
  });

  return (
    <div className={cn("relative flex flex-col gap-5", firstWait && "min-h-[min(60dvh,36rem)]")}>
      {loadError && (
        <InlineErrorRow
          message={msg("billing.wallet.load_error")}
          className="items-center py-2"
          action={
            <RetryIconButton
              label={msg("billing.wallet.retry")}
              loading={loading}
              onClick={refresh}
            />
          }
        />
      )}
      <section data-setup="wallet" className="flex flex-col gap-5">
        <div className="flex flex-col gap-2">
          <div
            className="flex items-center justify-between gap-4 border-b border-border/40 pb-3"
            aria-busy={syncing || shown.loading || undefined}
          >
            <span className="flex min-w-0 items-center gap-3">
              <Wallet aria-hidden="true" className={SETTINGS_ICON_CLASS} />
              <span className={SETTINGS_TITLE_CLASS}>{msg("billing.popover.title")}</span>
            </span>
            {/* Keep the prior balance visible until the checkout webhook arrives. */}
            <span
              className={cn(
                "text-sm font-medium text-foreground tabular-nums",
                syncing && "animate-pulse text-muted-foreground",
              )}
            >
              {available ? (
                <AnimatedNumber
                  value={totalCents}
                  format={(value) => formatCentsUsd(value, locale)}
                />
              ) : shown.loading ? (
                <Skeleton width={56} height={14} containerClassName="flex h-5 items-center" />
              ) : (
                "—"
              )}
            </span>
          </div>
          <WaitProgress wait={wait} label={msg("billing.wallet.syncing")} />
          {linkNeeded && <LinkAccountPrompt />}
          {available && status === "low" && (
            <span className={SETTINGS_DESCRIPTION_CLASS}>{msg("billing.chip.low_note")}</span>
          )}
        </div>

        <div>
          <AddFundsControls />
        </div>
      </section>

      <BillingDetails onLoad={setDetails} />
      <TransactionHistory onLoad={setHistory} />
      {/* One loader in place of every section, so the tab does not show three. */}
      <WaitProgress wait={firstWait} label={msg("share.loading")} floating />
    </div>
  );
}
