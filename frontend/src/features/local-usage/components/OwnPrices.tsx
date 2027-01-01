"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { UsagePrices } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Coins, PencilSimple, Trash } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { Segmented } from "@/shared/ui/segmented";
import { SettingsRow } from "@/shared/ui/settings-row";
import { BusyLabel } from "@/shared/ui/spinner";
import { PairedFields } from "@/shared/ui/paired-may";

const PARTS = ["input", "output", "cacheRead", "cacheWrite"] as const;
type Part = (typeof PARTS)[number];
/** The highest price that the backend accepts. */
const MAX_PRICE = 1_000_000;

interface Rule {
  model: string;
  kind: "price" | "name";
  countAs: string;
  price: Record<Part, string>;
}

const EMPTY: Rule = {
  model: "",
  kind: "price",
  countAs: "",
  price: { input: "", output: "", cacheRead: "", cacheWrite: "" },
};

const partLabel = (part: Part) =>
  part === "input"
    ? msg("localUsage.prices.input")
    : part === "output"
      ? msg("localUsage.prices.output")
      : part === "cacheRead"
        ? msg("localUsage.prices.cacheRead")
        : msg("localUsage.prices.cacheWrite");

/** A price as a number: null for an empty field, undefined for text that is not a price. */
function parsePrice(text: string): number | null | undefined {
  if (!text.trim()) return null;
  const value = Number(text);
  return Number.isFinite(value) && value >= 0 && value <= MAX_PRICE ? value : undefined;
}

function rulesOf({ prices, names }: UsagePrices): Rule[] {
  return [
    ...prices.map(({ model, ...price }) => ({
      ...EMPTY,
      model,
      price: Object.fromEntries(
        PARTS.map((part) => [part, String(price[part] ?? "")]),
      ) as Rule["price"],
    })),
    ...names.map(({ model, countAs }) => ({ ...EMPTY, kind: "name" as const, model, countAs })),
  ].sort((a, b) => a.model.localeCompare(b.model));
}

const remove = ({ kind, model }: Pick<Rule, "kind" | "model">) =>
  kind === "price"
    ? engineCall<UsagePrices>("usage", "setPrice", { model, price: null })
    : engineCall<UsagePrices>("usage", "setName", { model, countAs: null });

/** Save a rule. The rule that it replaces goes away only after the new one is safe. */
async function save(rule: Rule, before: Rule | null): Promise<UsagePrices> {
  const model = rule.model.trim();
  const saved =
    rule.kind === "price"
      ? await engineCall<UsagePrices>("usage", "setPrice", {
          model,
          price: Object.fromEntries(PARTS.map((part) => [part, parsePrice(rule.price[part])])),
        })
      : await engineCall<UsagePrices>("usage", "setName", { model, countAs: rule.countAs.trim() });
  return before && (before.model !== model || before.kind !== rule.kind) ? remove(before) : saved;
}

/**
 * The user's own model prices, and the models that count as another model. The engine keeps them, so
 * there is no row without it. `onChanged` runs after each change, because the costs change with it.
 */
export function OwnPrices({ onChanged }: { onChanged: () => void }) {
  const read = React.useCallback(() => engineCall<UsagePrices>("usage", "prices"), []);
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);
  const [changed, setChanged] = React.useState<UsagePrices | null>(null);
  const [open, setOpen] = React.useState(false);
  React.useEffect(() => setChanged(null), [data]);
  if (!shown) return null;
  const own = changed ?? data;
  if (!own && failed)
    return (
      <InlineErrorRow
        message={msg("localUsage.prices.loadFailed")}
        action={
          <Button size="sm" variant="outline" disabled={refreshing} onClick={() => void reload()}>
            {msg("settings.retry")}
          </Button>
        }
      />
    );
  const count = own ? own.prices.length + own.names.length : 0;
  return (
    <>
      <SettingsRow
        icon={Coins}
        label={msg("localUsage.prices.title")}
        description={
          count
            ? msg("localUsage.prices.count", { count })
            : msg("localUsage.prices.description")
        }
      >
        <PairedFields call="POST /local/engine/v1/usage/setPrice">
          <Button size="sm" variant="outline" disabled={!own} onClick={() => setOpen(true)}>
            {msg("project_actions.edit")}
          </Button>
        </PairedFields>
      </SettingsRow>
      {open && own && (
        <PricesDialog
          own={own}
          onSaved={(next) => {
            setChanged(next);
            onChanged();
          }}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function PricesDialog({
  own,
  onSaved,
  onClose,
}: {
  own: UsagePrices;
  onSaved: (own: UsagePrices) => void;
  onClose: () => void;
}) {
  const id = React.useId();
  const [rule, setRule] = React.useState(EMPTY);
  const [editing, setEditing] = React.useState<Rule | null>(null);
  const [removing, setRemoving] = React.useState<Rule | null>(null);
  const [busy, setBusy] = React.useState(false);
  const rules = rulesOf(own);

  const fill = (next: Rule | null) => {
    setEditing(next);
    setRule(next ?? EMPTY);
  };
  /** `gone` is the rule that the change takes away; the form keeps the text of another rule. */
  const change = async (request: Promise<UsagePrices>, gone: Rule | null = null) => {
    setBusy(true);
    try {
      onSaved(await request);
      if (!gone || (gone.kind === editing?.kind && gone.model === editing.model)) fill(null);
    } catch {
      toast.error(msg("localUsage.prices.saveFailed"));
    } finally {
      setBusy(false);
      setRemoving(null);
    }
  };
  const set = (patch: Partial<Rule>) => setRule((now) => ({ ...now, ...patch }));

  const model = rule.model.trim();
  const countAs = rule.countAs.trim();
  const bad = PARTS.filter((part) => parsePrice(rule.price[part]) === undefined);
  const sameModel = model !== "" && model === countAs;
  const complete =
    model !== "" &&
    (rule.kind === "name"
      ? countAs !== "" && !sameModel
      : bad.length === 0 && rule.price.input.trim() !== "" && rule.price.output.trim() !== "");

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{msg("localUsage.prices.title")}</DialogTitle>
          <DialogDescription>{msg("localUsage.prices.dialog")}</DialogDescription>
        </DialogHeader>
        {rules.length > 0 && (
          <ul className="max-h-60 divide-y divide-border overflow-y-auto border border-border">
            {rules.map((item) => (
              <li key={`${item.kind}:${item.model}`} className="flex items-center gap-1 px-3 py-2">
                <span className="min-w-0 flex-1 text-sm">
                  <bdi dir="ltr" className="block truncate text-start font-mono">
                    {item.model}
                  </bdi>
                  <span className="block truncate text-xs text-muted-foreground">
                    {item.kind === "name"
                      ? msg("localUsage.prices.countsAs", { model: item.countAs })
                      : msg("localUsage.prices.summary", {
                          input: item.price.input,
                          output: item.price.output,
                        })}
                  </span>
                </span>
                <TooltipButton tooltip={msg("project_actions.edit")}>
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    disabled={busy}
                    aria-label={msg("project_actions.edit_named", { name: item.model })}
                    onClick={() => fill(item)}
                  >
                    <PencilSimple aria-hidden="true" />
                  </Button>
                </TooltipButton>
                <TooltipButton tooltip={msg("project_actions.delete")}>
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    disabled={busy}
                    aria-label={msg("project_actions.delete_named", { name: item.model })}
                    onClick={() => setRemoving(item)}
                  >
                    <Trash aria-hidden="true" />
                  </Button>
                </TooltipButton>
              </li>
            ))}
          </ul>
        )}
        <form
          className="space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (complete) void change(save(rule, editing));
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor={`${id}-model`}>{msg("localUsage.prices.model")}</Label>
            <Input
              id={`${id}-model`}
              dir="ltr"
              className="font-mono"
              value={rule.model}
              maxLength={200}
              spellCheck={false}
              autoCapitalize="off"
              autoCorrect="off"
              onChange={(event) => set({ model: event.target.value })}
            />
          </div>
          <Segmented<Rule["kind"]>
            label={msg("localUsage.prices.kind")}
            size="sm"
            value={rule.kind}
            onChange={(kind) => set({ kind })}
            options={[
              { value: "price", label: msg("localUsage.prices.kind.price") },
              { value: "name", label: msg("localUsage.prices.kind.name") },
            ]}
          />
          {rule.kind === "price" ? (
            <div className="space-y-1.5">
              <div className="grid grid-cols-2 gap-3">
                {PARTS.map((part) => (
                  <div key={part} className="space-y-1.5">
                    <Label htmlFor={`${id}-${part}`}>{partLabel(part)}</Label>
                    <Input
                      id={`${id}-${part}`}
                      dir="ltr"
                      inputMode="decimal"
                      value={rule.price[part]}
                      maxLength={20}
                      aria-invalid={bad.includes(part)}
                      aria-describedby={`${id}-hint`}
                      onChange={(event) =>
                        set({ price: { ...rule.price, [part]: event.target.value } })
                      }
                    />
                  </div>
                ))}
              </div>
              <p
                id={`${id}-hint`}
                role={bad.length ? "alert" : undefined}
                className={bad.length ? "text-xs text-destructive" : "text-xs text-muted-foreground"}
              >
                {bad.length ? msg("localUsage.prices.invalid") : msg("localUsage.prices.hint")}
              </p>
            </div>
          ) : (
            <div className="space-y-1.5">
              <Label htmlFor={`${id}-as`}>{msg("localUsage.prices.countAs")}</Label>
              <Input
                id={`${id}-as`}
                dir="ltr"
                className="font-mono"
                value={rule.countAs}
                maxLength={200}
                spellCheck={false}
                autoCapitalize="off"
                autoCorrect="off"
                aria-invalid={sameModel}
                aria-describedby={sameModel ? `${id}-as-error` : undefined}
                onChange={(event) => set({ countAs: event.target.value })}
              />
              {sameModel && (
                <p id={`${id}-as-error`} role="alert" className="text-xs text-destructive">
                  {msg("localUsage.prices.sameModel")}
                </p>
              )}
            </div>
          )}
          <DialogFooter>
            {editing && (
              <Button type="button" variant="outline" disabled={busy} onClick={() => fill(null)}>
                {msg("project_actions.cancel")}
              </Button>
            )}
            <Button type="submit" disabled={busy || !complete}>
              <BusyLabel busy={busy} name="usage-price-save">
                {editing ? msg("project_actions.save") : msg("localUsage.prices.add")}
              </BusyLabel>
            </Button>
          </DialogFooter>
        </form>
        <ConfirmDialog
          open={removing !== null}
          onOpenChange={(open) => !open && setRemoving(null)}
          title={msg("project_actions.delete_title", { name: removing?.model ?? "" })}
          description={msg("localUsage.prices.deleteDescription")}
          confirmLabel={msg("project_actions.delete")}
          cancelLabel={msg("project_actions.cancel")}
          variant="danger"
          pending={busy}
          pendingName="usage-price-delete"
          onConfirm={() => removing && void change(remove(removing), removing)}
        />
      </DialogContent>
    </Dialog>
  );
}
