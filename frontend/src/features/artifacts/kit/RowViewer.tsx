"use client";

/**
 * The kit's row viewer (SKY-1054): the current row's fields as text, long
 * text, JSON or an image from a URL. Each value takes its own text
 * direction, so a Hebrew cell reads right to left in an English view.
 */

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { Button } from "@/shared/ui/primitives/button";

import type { KitState } from "./ComponentView";
import type { RowViewerNode, ViewField } from "./schema";

function asText(value: unknown): string {
  if (value === undefined || value === null) return "";
  return typeof value === "string" ? value : JSON.stringify(value);
}

function asJson(value: unknown): string {
  if (typeof value === "string") {
    try {
      return JSON.stringify(JSON.parse(value), null, 2);
    } catch {
      return value;
    }
  }
  return JSON.stringify(value ?? null, null, 2);
}

/**
 * Accept only an https address for an image.
 *
 * Args:
 *   value: The cell's value.
 *
 * Returns:
 *   The https URL, or null.
 */
export function imageSource(value: unknown): string | null {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value.trim());
    return url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}

/**
 * Show an image from a row only after the user asks for it.
 *
 * Args:
 *   src: The https URL.
 *   alt: The image's text alternative.
 */
function RowImage({ src, alt }: { src: string; alt: string }) {
  // The kit draws in the app's own page, not in the sandboxed artifact frame and its
  // CSP. A row value must not make the browser call any host by itself (tracking, data
  // leaks), so the request goes out only on the user's click.
  const [shown, setShown] = React.useState(false);
  if (!shown) {
    return (
      <Button type="button" variant="outline" size="xs" className="self-start" onClick={() => setShown(true)}>
        <span dir="auto" className="truncate">
          {formatMsg("artifacts.kit.row.load_image", { host: new URL(src).host })}
        </span>
      </Button>
    );
  }
  return (
    // A plain img: the URL comes from the dataset, on any host, which next/image does not allow.
    <img
      src={src}
      alt={alt}
      loading="lazy"
      referrerPolicy="no-referrer"
      className="max-h-80 max-w-full rounded-md border object-contain"
    />
  );
}

function FieldValue({ field, value }: { field: ViewField; value: unknown }) {
  if (value === undefined || value === null || value === "") {
    return <p className="text-sm text-muted-foreground">{msg("artifacts.kit.row.empty_cell")}</p>;
  }
  switch (field.format) {
    case "image_url": {
      const src = imageSource(value);
      if (!src) return <p className="text-sm text-muted-foreground">{msg("artifacts.kit.row.bad_image")}</p>;
      // A new URL, as on the next row, asks again.
      return (
        <RowImage key={src} src={src} alt={formatMsg("artifacts.kit.row.image_alt", { column: field.label ?? field.column })} />
      );
    }
    case "json":
      return (
        <pre dir="ltr" className="max-h-80 overflow-auto rounded-md bg-muted p-2 text-start text-xs whitespace-pre-wrap">
          {asJson(value)}
        </pre>
      );
    case "long_text":
      return (
        <p dir="auto" className="max-h-96 overflow-auto text-sm leading-relaxed whitespace-pre-wrap">
          {asText(value)}
        </p>
      );
    case "text":
      return (
        <p dir="auto" className="text-sm break-words">
          {asText(value)}
        </p>
      );
  }
}

/**
 * Show the current row.
 *
 * Args:
 *   node: The row viewer's description.
 *   kit: The view's state.
 */
export function RowViewer({ node, kit }: { node: RowViewerNode; kit: KitState }) {
  const row = kit.current;
  const fields = React.useMemo<ViewField[]>(() => {
    if (node.fields) return node.fields;
    const written = new Set(kit.view.controls.map((c) => c.column));
    return kit.data.columns.filter((column) => !written.has(column)).map((column) => ({ column, format: "text" }));
  }, [node.fields, kit.view.controls, kit.data.columns]);
  if (!row) return <p className="text-sm text-muted-foreground">{msg("artifacts.kit.row.none")}</p>;
  return (
    <section
      aria-label={formatMsg("artifacts.kit.row.title", { n: kit.position + 1 })}
      className="flex min-w-0 flex-col gap-3 rounded-lg border p-3"
    >
      <dl className="flex flex-col gap-3">
        {fields.map((field) => (
          <div key={field.column} className="flex min-w-0 flex-col gap-1">
            <dt dir="auto" className="text-xs font-medium text-muted-foreground">
              {field.label ?? field.column}
            </dt>
            <dd className="min-w-0">
              <FieldValue field={field} value={kit.valueOf(row, field.column)} />
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
