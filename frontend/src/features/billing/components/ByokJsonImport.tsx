"use client";

import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import * as React from "react";
import { BracketsCurly, CaretDown, Check, Eraser, Lightbulb } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { toast } from "react-toastify";
import { msg, formatMsg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { ApiError } from "@/shared/lib/api";
import { userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import { FOCUS_RING } from "@/shared/lib/focus-ring";
import { Carousel } from "@/shared/ui/carousel";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import {
  SETTINGS_DESCRIPTION_CLASS,
  SETTINGS_ICON_CLASS,
  SETTINGS_TITLE_CLASS,
} from "@/shared/ui/settings-row";
import { useByokKeys } from "../providers/byok-provider";
import { BYOK_PROVIDERS, CUSTOM_PROVIDER_SLUG } from "../lib/byok";
import { MaskedKey } from "./MaskedKey";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { Textarea } from "@/shared/ui/primitives/textarea";

/** One connection entry parsed and validated from the pasted JSON. */
interface ParsedConnection {
  provider: string;
  api_key: string;
  api_base?: string;
  label?: string;
  params?: Record<string, unknown>;
}

/** Outcome of validating the textarea: the clean rows plus any blocking errors. */
interface Validation {
  ok: boolean;
  connections: ParsedConnection[];
  errors: KeyProblem[];
}

/** What is wrong with one key. */
interface KeyProblem {
  /** The key's place in the list, from 1. It names a key that has no provider and no label. */
  entry?: number;
  provider?: string;
  label?: string;
  reasons: string[];
}

const ENTRY_FIELDS = new Set(["provider", "api_key", "api_base", "label", "params"]);
const OFFERED_SET = new Set(BYOK_PROVIDERS.map((p) => p.slug));
const LABEL_FOR: Record<string, string> = Object.fromEntries(
  BYOK_PROVIDERS.map((p) => [p.slug, p.label]),
);

// The comments say which fields are required, so the form needs no legend for them.
const exampleJson = () => `[
  {
    "provider": "openai", // required
    "api_key": "sk-...", // required
    "label": "My OpenAI key" // optional
  },
  {
    "provider": "custom", // any OpenAI-compatible server
${
  isLocalMode()
    ? `    "api_base": "http://localhost:11434/v1", // required for custom, else optional
    "api_key": "", // optional for a local server
    "label": "Ollama" // optional`
    : `    "api_key": "abc123", // required
    "api_base": "https://api.example.com/v1", // required for custom, else optional
    "label": "My gateway" // optional`
}
  }
]`;

/** Parse JSON that may hold `//` comments, as the example does. A `//` inside a string stays. */
function parseJson(raw: string): unknown {
  return JSON.parse(
    raw.replace(/"(?:\\.|[^"\\])*"|\/\/.*/g, (part) => (part.startsWith('"') ? part : "")),
  );
}

const JSON_TOKENS = /"(?:\\.|[^"\\])*"|\/\/.*|[{}[\],:]|[^\s{}[\],:"/]+/g;

/** Indent valid JSON by two spaces and keep its `//` comments where they are. */
function formatJson(raw: string): string {
  const tokens = [...raw.matchAll(JSON_TOKENS)];
  let out = "";
  let depth = 0;
  let newLine = false;
  let end = 0;
  tokens.forEach((match, i) => {
    const token = match[0].trimEnd();
    const closes = token === "}" || token === "]";
    const opened = tokens[i - 1]?.[0];
    const empty = closes && (opened === "{" || opened === "[");
    if (closes) depth -= 1;
    if (token.startsWith("//")) {
      // A comment stays on the line of the value it explains.
      const ownLine = raw.slice(end, match.index).includes("\n");
      out += !out ? "" : ownLine ? `\n${"  ".repeat(depth)}` : " ";
    } else if (!empty && (newLine || closes)) {
      out += `\n${"  ".repeat(depth)}`;
    }
    out += token === ":" ? ": " : token;
    if (token === "{" || token === "[") depth += 1;
    newLine = token.startsWith("//") || token === "," || token === "{" || token === "[";
    end = match.index + match[0].length;
  });
  return out;
}

/** The source text of each connection, with the comments inside it. */
function connectionSources(raw: string): string[] {
  const sources: string[] = [];
  let depth = 0;
  let start = 0;
  for (const { 0: token, index } of raw.matchAll(JSON_TOKENS)) {
    if (token === "{") {
      if (depth === 0) start = index;
      depth += 1;
    } else if (token === "}") {
      depth -= 1;
      if (depth === 0) sources.push(raw.slice(start, index + 1));
    }
  }
  return sources;
}

/** A provider label for display: the brand name, "Custom provider", or the raw slug if unknown. */
function providerLabel(slug: string): string {
  if (slug === CUSTOM_PROVIDER_SLUG) return msg("settings.keys.custom_provider");
  return LABEL_FOR[slug] ?? slug;
}

/** True when a string parses as an http(s) URL — guards the optional api_base. */
function isHttpUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:";
  } catch {
    return false;
  }
}

/**
 * Parse + validate the textarea into connection rows.
 *
 * Accepts a JSON array (or a single object). Each item is checked for the
 * required `provider`/`api_key`, a provider in our offered set (or `custom`
 * with an `api_base`), a well-formed `api_base`, a text `api_key`, and no
 * unknown field. Problems land in `errors`. The clean rows are
 * collected in `connections` so a paste with one bad item can still preview the
 * good ones (import stays gated on zero errors).
 */
function validate(raw: string): Validation {
  let data: unknown;
  try {
    data = parseJson(raw);
  } catch {
    return {
      ok: false,
      connections: [],
      errors: [{ reasons: [msg("settings.keys.json_err_parse")] }],
    };
  }

  const list = Array.isArray(data) ? data : [data];
  const errors: KeyProblem[] = [];
  const connections: ParsedConnection[] = [];

  list.forEach((entry, i) => {
    if (typeof entry !== "object" || entry === null || Array.isArray(entry)) {
      errors.push({ entry: i + 1, reasons: [msg("settings.keys.json_err_not_object")] });
      return;
    }
    const e = entry as Record<string, unknown>;
    const provider = typeof e.provider === "string" ? e.provider.trim() : "";
    const apiKey = typeof e.api_key === "string" ? e.api_key.trim() : "";
    const apiBase = typeof e.api_base === "string" ? e.api_base.trim() : "";
    const label = typeof e.label === "string" ? e.label.trim() : "";

    const reasons: string[] = [];
    if (!provider) {
      reasons.push(formatMsg("settings.keys.json_err_missing", { field: "provider" }));
    }
    if (e.api_key !== undefined && typeof e.api_key !== "string") {
      reasons.push(formatMsg("settings.keys.json_err_type", { field: "api_key" }));
    } else if (!apiKey && !(provider === CUSTOM_PROVIDER_SLUG && isLocalMode())) {
      // Only a model server on the user's own machine, such as Ollama, may have no key.
      reasons.push(formatMsg("settings.keys.json_err_missing", { field: "api_key" }));
    }
    if (provider && provider !== CUSTOM_PROVIDER_SLUG && !OFFERED_SET.has(provider)) {
      reasons.push(formatMsg("settings.keys.json_err_provider", { value: provider }));
    }
    for (const field of ["api_base", "label"]) {
      if (e[field] != null && typeof e[field] !== "string") {
        reasons.push(formatMsg("settings.keys.json_err_type", { field }));
      }
    }
    if (e.params != null && (typeof e.params !== "object" || Array.isArray(e.params))) {
      reasons.push(formatMsg("settings.keys.json_err_object", { field: "params" }));
    }
    if (
      provider === CUSTOM_PROVIDER_SLUG &&
      !apiBase &&
      (e.api_base == null || typeof e.api_base === "string")
    ) {
      reasons.push(msg("settings.keys.json_err_custom_base"));
    }
    if (apiBase && !isHttpUrl(apiBase)) {
      reasons.push(msg("settings.keys.json_err_base"));
    }
    // A misspelled "api_key" would otherwise read as a server without a key.
    for (const field of Object.keys(e)) {
      if (!ENTRY_FIELDS.has(field)) {
        reasons.push(formatMsg("settings.keys.json_err_unknown", { field }));
      }
    }

    if (reasons.length > 0) {
      errors.push({ entry: i + 1, provider, label, reasons });
    } else {
      connections.push({
        provider,
        api_key: apiKey,
        api_base: apiBase || undefined,
        label: label || undefined,
        params: (e.params as Record<string, unknown> | null | undefined) ?? undefined,
      });
    }
  });

  return { ok: errors.length === 0 && connections.length > 0, connections, errors };
}

/** Say why a key was not saved, and what to do about it. */
function importReason(err: unknown, { provider, label, api_base: base }: ParsedConnection): string {
  const name = provider === CUSTOM_PROVIDER_SLUG && label ? label : providerLabel(provider);
  switch (err instanceof ApiError ? err.code : undefined) {
    case "billing.byok_key_rejected":
      return formatMsg("settings.keys.json_err_rejected", { provider: name });
    case "billing.byok_key_unverifiable":
      return base
        ? formatMsg("settings.keys.json_err_unchecked_base", { base })
        : formatMsg("settings.keys.json_err_unchecked", { provider: name });
    case "billing.byok_invalid_endpoint":
      if (!base) return userErrorMessage(err);
      return isLocalMode()
        ? formatMsg("settings.keys.json_err_endpoint_local", { base })
        : formatMsg("settings.keys.json_err_endpoint", { base });
    default:
      return userErrorMessage(err);
  }
}

/** Which key a problem is about: the provider's logo and name, and the key's label. */
function ProblemTitle({ provider, label }: KeyProblem) {
  const custom = provider === CUSTOM_PROVIDER_SLUG;
  const known = custom || (provider !== undefined && OFFERED_SET.has(provider));
  const name = [custom && label ? "" : provider && providerLabel(provider), label]
    .filter(Boolean)
    .join(" · ");
  return (
    <span className="flex items-center gap-1.5">
      {/* An unknown name has no logo, and a lookup would run for each letter typed. */}
      {known && <ProviderLogo slug={provider!} size={16} />}
      <span className="min-w-0 truncate" dir="auto">
        {name}
      </span>
    </span>
  );
}

/** The problems of the keys, one key at a time. */
function KeyProblems({ title, problems }: { title?: string; problems: KeyProblem[] }) {
  const renderProblem = (problem: KeyProblem) => (
    <InlineErrorRow
      title={
        problem.provider || problem.label ? (
          <ProblemTitle {...problem} />
        ) : (
          problem.entry && formatMsg("settings.keys.json_entry", { n: problem.entry })
        )
      }
      message={problem.reasons.map((reason, i) => (
        <p key={i} dir="auto">
          {reason}
        </p>
      ))}
    />
  );
  const [first] = problems;
  if (!first) return null;
  if (problems.length === 1) return renderProblem(first);
  return (
    <Carousel
      equalHeight
      // The slide area's own round corners would cut the corners of the error's border.
      bodyClassName="rounded-none"
      title={title}
      ariaLabel={title ?? msg("settings.keys.json_title")}
      items={problems}
      itemKey={(_, i) => String(i)}
      renderItem={renderProblem}
    />
  );
}

/**
 * Advanced JSON importer for BYOK connections — a power-user escape hatch.
 *
 * Collapsed by default under the provider rows. Expanded, it's a small import
 * wizard: paste a JSON array, optionally pull in an example or pretty-print it,
 * then Validate to see a per-item error pass and a masked preview table
 * before committing. Import sends every row through the same vault `addKey` as
 * the manual form (encrypt-at-rest + verify on entry), so each row is one more
 * key of its provider and never replaces a saved one — the
 * bulk path feeds the front door, it never bypasses it.
 */
export function ByokJsonImport() {
  const { addKey } = useByokKeys();
  const [open, setOpen] = React.useState(false);
  const [text, setText] = React.useState("");
  const [showResults, setShowResults] = React.useState(false);
  const [busy, setBusy] = React.useState(false);

  const [exampleAdded, setExampleAdded] = React.useState(false);
  // Why each key of the last import was not saved. Any change to the text clears it.
  const [failures, setFailures] = React.useState<KeyProblem[]>([]);

  const changeText = (next: string) => {
    setText(next);
    setFailures([]);
  };

  const result = React.useMemo<Validation | null>(
    () => (text.trim() ? validate(text) : null),
    [text],
  );

  React.useEffect(() => {
    if (!exampleAdded) return;
    const timer = setTimeout(() => setExampleAdded(false), 1500);
    return () => clearTimeout(timer);
  }, [exampleAdded]);

  const handleUseExample = () => {
    changeText(exampleJson());
    setShowResults(false);
    setExampleAdded(true);
  };

  const handleFormat = () => {
    try {
      parseJson(text);
      changeText(formatJson(text));
      toast.success(msg("settings.keys.json_formatted"), { toastId: "byok-json-formatted" });
    } catch {
      // Can't pretty-print invalid JSON — reveal the parse error instead.
      setShowResults(true);
    }
  };

  const handleValidate = () => {
    setShowResults(true);
    if (!result?.ok) return;
    // The fixed id keeps repeated clicks from stacking toasts.
    toast.success(formatMsg("settings.keys.json_valid", { count: result.connections.length }), {
      toastId: "byok-json-valid",
    });
  };

  const handleImport = async () => {
    if (!result?.ok) return;
    setBusy(true);
    setFailures([]);
    let imported = 0;
    const problems: KeyProblem[] = [];
    const sources = connectionSources(text);
    const failedSources: string[] = [];
    // One toast shows while the provider checks each key, then turns into the result.
    const toastId = toast.loading(
      formatMsg("settings.keys.json_checking", { count: result.connections.length }),
    );
    try {
      for (const [i, c] of result.connections.entries()) {
        try {
          await addKey(c.provider, c.api_key, {
            apiBase: c.api_base ?? null,
            label: c.label ?? null,
            params: c.params,
          });
          imported += 1;
        } catch (err) {
          failedSources.push(sources[i]!);
          problems.push({
            provider: c.provider,
            label: c.label,
            reasons: [importReason(err, c)],
          });
        }
      }
      if (problems.length === 0) {
        toast.update(toastId, {
          render: formatMsg("settings.keys.json_imported", { count: imported }),
          type: "success",
          isLoading: false,
          autoClose: 5000,
        });
        setText("");
        setShowResults(false);
        setOpen(false);
      } else {
        toast.update(toastId, {
          render: formatMsg("settings.keys.json_partial", {
            ok: imported,
            total: imported + problems.length,
            failed: problems.length,
          }),
          type: "warning",
          isLoading: false,
          autoClose: 5000,
        });
        // Only the rows that failed stay, so another import does not add the others twice.
        if (imported > 0) setText(formatJson(`[${failedSources.join(",")}]`));
        setFailures(problems);
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="border-t border-border/40 pt-3">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className={cn(
          "flex min-h-8 w-full cursor-pointer items-center justify-between rounded-md text-xs font-medium text-muted-foreground transition-colors hover:text-foreground",
          FOCUS_RING,
        )}
      >
        {msg("settings.keys.json_advanced")}
        <CaretDown className={cn("size-3.5 transition-transform", open && "rotate-180")} />
      </button>

      {open && (
        <div className="mt-3 flex flex-col gap-3 animate-in fade-in-0 slide-in-from-top-1">
          <div className="flex flex-col gap-1">
            <span className={cn("flex items-center gap-3", SETTINGS_TITLE_CLASS)}>
              <BracketsCurly className={SETTINGS_ICON_CLASS} aria-hidden="true" />
              {msg("settings.keys.json_title")}
            </span>
            <p className={SETTINGS_DESCRIPTION_CLASS}>
              {msg("settings.keys.json_intro")}
            </p>
          </div>

          <div
            dir="ltr"
            className="flex flex-col rounded-xl border border-border/60 focus-within:border-ring"
          >
            <div className="flex items-center gap-1 rounded-t-xl border-b border-border-subtle bg-muted px-3 py-1.5 text-[0.6875rem]">
              <span className="flex-1 font-semibold tracking-wide text-[var(--text-2)]">JSON</span>
              <TooltipButton tooltip={msg("settings.keys.json_use_example")} side="top">
                <Button
                  variant="ghost"
                  size="icon-sm"
                  onClick={handleUseExample}
                  disabled={busy}
                  className="text-muted-foreground hover:text-foreground"
                  aria-label={msg("settings.keys.json_use_example")}
                >
                  {exampleAdded ? (
                    <Check
                      className="size-3.5 text-[var(--status-success)] animate-in fade-in-0 zoom-in-75 motion-reduce:animate-none"
                      aria-hidden="true"
                    />
                  ) : (
                    <Lightbulb className="size-3.5" aria-hidden="true" />
                  )}
                </Button>
              </TooltipButton>
              <TooltipButton tooltip={msg("settings.keys.json_format")} side="top">
                <Button
                  variant="ghost"
                  size="icon-sm"
                  onClick={handleFormat}
                  disabled={busy || !text.trim()}
                  className="text-muted-foreground hover:text-foreground"
                  aria-label={msg("settings.keys.json_format")}
                >
                  <Eraser className="size-3.5" aria-hidden="true" />
                </Button>
              </TooltipButton>
              <TooltipButton tooltip={msg("settings.keys.json_validate")} side="top">
                <Button
                  variant="ghost"
                  size="icon-sm"
                  onClick={handleValidate}
                  disabled={busy || !text.trim()}
                  className="text-muted-foreground hover:text-foreground"
                  aria-label={msg("settings.keys.json_validate")}
                >
                  <Check className="size-3.5 group-hover/btn:scale-110" aria-hidden="true" />
                </Button>
              </TooltipButton>
            </div>
            <Textarea
              dir="ltr"
              spellCheck={false}
              value={text}
              // The import replaces the text when it ends, so an edit now would be lost.
              readOnly={busy}
              onChange={(e) => changeText(e.target.value)}
              placeholder={exampleJson()}
              data-tab-fill={exampleJson()}
              aria-label={msg("settings.keys.json_title")}
              className="h-60 resize-y rounded-t-none rounded-b-xl border-0 font-mono text-xs shadow-none focus-visible:ring-0"
            />
          </div>

          {showResults && result && (
            <div className="flex flex-col gap-2.5 animate-in fade-in-0">
              {result.errors.length > 0 ? (
                <KeyProblems
                  title={formatMsg("settings.keys.json_errors_heading", {
                    count: result.errors.reduce((sum, e) => sum + e.reasons.length, 0),
                  })}
                  problems={result.errors}
                />
              ) : (
                <>
                  <div className="overflow-x-auto rounded-md border border-border/50">
                    <div className="grid min-w-[560px] grid-cols-[1fr_1fr_1.1fr_1.7fr] items-center gap-2 border-b border-border/50 bg-muted/40 px-3 py-1.5 text-[0.625rem] font-medium uppercase tracking-wide text-muted-foreground">
                      <span className="text-start">{msg("settings.keys.json_col_provider")}</span>
                      <span className="text-start">{msg("settings.keys.json_col_label")}</span>
                      <span className="text-start">{msg("settings.keys.json_col_base")}</span>
                      <span className="text-start">{msg("settings.keys.json_col_key")}</span>
                    </div>
                    {result.connections.map((c, i) => (
                      <div
                        key={i}
                        className="grid min-w-[560px] grid-cols-[1fr_1fr_1.1fr_1.7fr] items-center gap-2 px-3 py-2 text-xs [&:not(:last-child)]:border-b [&:not(:last-child)]:border-border/40"
                      >
                        <span className="flex min-w-0 items-center gap-1.5">
                          <ProviderLogo slug={c.provider} size={16} />
                          <span className="truncate text-foreground">
                            {providerLabel(c.provider)}
                          </span>
                        </span>
                        <span className="truncate text-muted-foreground" dir="auto">
                          {c.label || "—"}
                        </span>
                        <span
                          className="truncate font-mono text-[0.6875rem] text-muted-foreground"
                          dir="ltr"
                        >
                          {c.api_base || msg("settings.keys.json_base_default")}
                        </span>
                        <div className="min-w-0 text-[0.6875rem]">
                          {c.api_key ? (
                            <MaskedKey
                              tail={c.api_key.length > 4 ? c.api_key.slice(-4) : ""}
                              length={c.api_key.length}
                            />
                          ) : (
                            <span className="text-muted-foreground">
                              {msg("settings.keys.no_key")}
                            </span>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>

                  <Button
                    variant="outline"
                    size="sm"
                    className="w-full"
                    onClick={handleImport}
                    disabled={busy}
                  >
                    {busy ? (
                      <Spinner />
                    ) : (
                      formatMsg("settings.keys.json_import_count", {
                        count: result.connections.length,
                      })
                    )}
                  </Button>
                </>
              )}
            </div>
          )}

          <KeyProblems problems={failures} />
        </div>
      )}
    </div>
  );
}
