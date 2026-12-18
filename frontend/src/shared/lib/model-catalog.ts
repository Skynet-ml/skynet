import type { CatalogModel, ModelCatalogResponse } from "@/shared/types/api";
import {
  fetchWithAuthRetry,
  getByokModels,
  getHostedModels,
  hostedRunsAvailable,
} from "@/shared/lib/api";
import { supportsEffortSlider } from "@/shared/lib/model-efforts";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";

// Resolve lazily — a module-load const races the injected window.__APP_ENV__
// and freezes the build-time localhost fallback. See shared/lib/api.ts.
const apiBase = () => getRuntimeEnv().apiUrl;
const LS_KEY = "app:model-catalog";

const EMPTY_CATALOG: ModelCatalogResponse = { providers: [], models: [] };

function isModelCatalogResponse(value: unknown): value is ModelCatalogResponse {
  if (!value || typeof value !== "object") return false;
  const candidate = value as Partial<ModelCatalogResponse>;
  return Array.isArray(candidate.providers) && Array.isArray(candidate.models);
}

/** Exclude retired model choices from both fresh responses and old browser caches. */
function supportedCatalog(catalog: ModelCatalogResponse): ModelCatalogResponse {
  return { ...catalog, models: catalog.models.filter(supportsEffortSlider) };
}

/**
 * The supported catalog plus its custom-endpoint rows. Only the Mac's own
 * backend lists those rows: they take no effort level, and it runs them on
 * the saved key. A custom endpoint is a provider with its own base URL and no
 * data center.
 */
function supportedByokCatalog(catalog: ModelCatalogResponse): ModelCatalogResponse {
  const custom = new Set(
    catalog.providers.filter((p) => p.default_base_url && !p.data_center).map((p) => p.slug),
  );
  return {
    ...catalog,
    models: catalog.models.filter(
      (m) => supportsEffortSlider(m) || custom.has(m.byok_provider ?? m.provider),
    ),
  };
}

// Stale-while-revalidate: serve whatever the last load stored — no TTL. An
// expired cache used to leave the model menu empty for the seconds the
// LiteLLM round-trip takes; a slightly stale list beats a blank one, and the
// module-load fetch below replaces it as soon as fresh data lands.
let _cache: ModelCatalogResponse | null = null;
try {
  const raw = typeof window !== "undefined" ? localStorage.getItem(LS_KEY) : null;
  if (raw) {
    const parsed = JSON.parse(raw) as { ts?: unknown; data?: unknown };
    if (isModelCatalogResponse(parsed.data)) {
      _cache = supportedCatalog(parsed.data);
    }
  }
} catch {
  /* ignore parse errors */
}

const _ready: Promise<ModelCatalogResponse> =
  typeof window === "undefined"
    ? Promise.resolve(_cache ?? EMPTY_CATALOG)
    : (async () => {
        try {
          const res = await fetch(`${apiBase()}/models`);
          if (!res.ok) throw new Error(`Server error: ${res.status}`);
          const data: unknown = await res.json();
          if (!isModelCatalogResponse(data)) throw new Error("Invalid model catalog response");
          _cache = supportedCatalog(data);
          try {
            localStorage.setItem(LS_KEY, JSON.stringify({ data, ts: Date.now() }));
          } catch {}
          return supportedCatalog(data);
        } catch {
          if (_cache) return _cache;
          _cache = EMPTY_CATALOG;
          return EMPTY_CATALOG;
        }
      })();

/** Check live priority and Ultrafast support for the selected OpenRouter model. */
export async function getModelFastMode(
  model: string,
): Promise<{ fast: boolean; ultrafast: boolean }> {
  const res = await fetchWithAuthRetry(
    `${apiBase()}/models/fast-mode?model=${encodeURIComponent(model)}`,
    {},
  );
  if (!res.ok) return { fast: false, ultrafast: false };
  const data: unknown = await res.json();
  const flags = data && typeof data === "object" ? (data as Record<string, unknown>) : {};
  return { fast: flags.supports_fast === true, ultrafast: flags.supports_ultrafast === true };
}

export function getModelCatalog(): Promise<ModelCatalogResponse> {
  return _ready;
}

/** Synchronously inspect the cached catalog (returns null only before first fetch resolves). */
export function cachedCatalog(): ModelCatalogResponse | null {
  return _cache;
}

// The web catalog for a Remote run from a linked Mac (SKY-340): hosted prices
// and offers its own models, so the Mac's local list must not stand in for it.
let _hostedCache: ModelCatalogResponse | null = null;
let _hostedReady: Promise<ModelCatalogResponse> | null = null;

export function getHostedModelCatalog(): Promise<ModelCatalogResponse> {
  if (_hostedReady) return _hostedReady;
  if (typeof window === "undefined") return Promise.resolve(EMPTY_CATALOG);
  // Without a link a hosted request goes to this Mac, whose list is empty.
  if (!hostedRunsAvailable()) return Promise.reject(new Error("No linked web account"));
  _hostedReady = (async () => {
    try {
      const data: unknown = await getHostedModels();
      if (!isModelCatalogResponse(data)) throw new Error("Invalid hosted catalog response");
      _hostedCache = supportedCatalog(data);
      return supportedCatalog(data);
    } catch (err) {
      // Reset and reject, so a caller never keeps an empty list as the web's
      // catalog and the next ask can retry after a dropped link.
      _hostedReady = null;
      throw err;
    }
  })();
  return _hostedReady;
}

/** Synchronously inspect the cached web catalog (null before its first fetch resolves). */
export function cachedHostedCatalog(): ModelCatalogResponse | null {
  return _hostedCache;
}

// BYOK catalog — every offered provider's models, regardless of platform keys
// (a BYOK run pays with the user's own key). Fetched lazily on first need (only
// in BYOK mode), not at module load, and held in memory for the session.
let _byokCache: ModelCatalogResponse | null = null;
let _byokReady: Promise<ModelCatalogResponse> | null = null;

export function getByokModelCatalog(): Promise<ModelCatalogResponse> {
  if (_byokReady) return _byokReady;
  if (typeof window === "undefined") return Promise.resolve(EMPTY_CATALOG);
  _byokReady = (async () => {
    try {
      const data: unknown = await getByokModels();
      if (!isModelCatalogResponse(data)) throw new Error("Invalid BYOK catalog response");
      _byokCache = supportedByokCatalog(data);
      return supportedByokCatalog(data);
    } catch {
      // Reset so a transient failure can retry on the next BYOK switch.
      _byokReady = null;
      return _byokCache ?? EMPTY_CATALOG;
    }
  })();
  return _byokReady;
}

const _byokListeners = new Set<() => void>();

/** Call `listener` after each provider connection change; returns the unsubscribe. */
export function onByokModelCatalogChange(listener: () => void): () => void {
  _byokListeners.add(listener);
  return () => {
    _byokListeners.delete(listener);
  };
}

/** Drop the account-scoped BYOK catalog after a provider connection changes. */
export function invalidateByokModelCatalog(): void {
  _byokCache = null;
  _byokReady = null;
  for (const listener of [..._byokListeners]) listener();
}

/** Synchronously inspect the cached BYOK catalog (null before its first fetch resolves). */
export function cachedByokCatalog(): ModelCatalogResponse | null {
  return _byokCache;
}

// The web account's BYOK catalog for a Remote run from a linked Mac. The web
// lists only the models of its verified keys, and the Mac cannot read those
// keys, so this list alone says what the web account's keys can run.
let _hostedByokCache: ModelCatalogResponse | null = null;
let _hostedByokReady: Promise<ModelCatalogResponse> | null = null;

/**
 * Fetch the web account's BYOK catalog. Each call after the last one settles
 * fetches again, so a key added on the web shows when the dialog reopens;
 * calls during one fetch share it. A failure rejects, so a dropped link never
 * reads as an account with no keys.
 */
export function getHostedByokModelCatalog(): Promise<ModelCatalogResponse> {
  if (_hostedByokReady) return _hostedByokReady;
  if (typeof window === "undefined") return Promise.resolve(EMPTY_CATALOG);
  _hostedByokReady = (async () => {
    try {
      const data: unknown = await getByokModels("hosted");
      if (!isModelCatalogResponse(data)) throw new Error("Invalid hosted BYOK catalog response");
      _hostedByokCache = supportedCatalog(data);
      return _hostedByokCache;
    } finally {
      _hostedByokReady = null;
    }
  })();
  return _hostedByokReady;
}

/** Synchronously inspect the cached web BYOK catalog (null before its first fetch resolves). */
export function cachedHostedByokCatalog(): ModelCatalogResponse | null {
  return _hostedByokCache;
}

export type ModelRanking = "best_value" | "smartest" | "fastest";

/**
 * Price of one token at Artificial Analysis's 3:1 input:output blend, or null
 * without both prices. One price alone misranks models: a cheap input with a
 * dear output looked like the best value.
 */
function blendedPricePerToken(m: CatalogModel): number | null {
  if (m.input_cost_per_token == null || m.output_cost_per_token == null) return null;
  return (3 * m.input_cost_per_token + m.output_cost_per_token) / 4;
}

/** Benchmark points per blended dollar (infinite when free), or null without both a score and a price. */
function scorePerDollar(m: CatalogModel): number | null {
  const price = blendedPricePerToken(m);
  if (m.intelligence_index == null || price == null) return null;
  if (price === 0) return Number.POSITIVE_INFINITY;
  return m.intelligence_index / price;
}

const nameOf = (m: CatalogModel) => m.display_name || m.label || m.value;

/** Sort by `key` descending, then intelligence index descending, then name. */
function bestFirst(key: (m: CatalogModel) => number) {
  return (a: CatalogModel, b: CatalogModel) =>
    key(b) - key(a) ||
    (b.intelligence_index ?? -1) - (a.intelligence_index ?? -1) ||
    nameOf(a).localeCompare(nameOf(b));
}

const byScore = bestFirst((m) => m.intelligence_index ?? -1);

// Two free models compare Infinity - Infinity = NaN, which is falsy, so the
// score breaks that tie.
const byValue = bestFirst((m) => scorePerDollar(m) ?? -1);

/** The tab's measure for one model: points per blended dollar, intelligence index, or output tokens per second. Null when the model has none. */
export function rankMeasure(m: CatalogModel, ranking: ModelRanking): number | null {
  if (ranking === "fastest") return m.throughput_tps || null;
  if (ranking === "smartest") return m.intelligence_index ?? null;
  return scorePerDollar(m);
}

/**
 * Order models for one picker tab, the best by that tab's measure first. Ties
 * go to the higher score, then the name. Models without the measure (BYOK
 * routes, CLI slugs, unscored models) follow by name, so every model stays
 * pickable.
 */
export function rankModels(models: CatalogModel[], ranking: ModelRanking): CatalogModel[] {
  const measured = models.filter((m) => rankMeasure(m, ranking) !== null);
  const rest = models
    .filter((m) => rankMeasure(m, ranking) === null)
    .sort((a, b) => nameOf(a).localeCompare(nameOf(b)));
  const order =
    ranking === "fastest"
      ? bestFirst((m) => m.throughput_tps ?? 0)
      : ranking === "smartest"
        ? byScore
        : byValue;
  return [...measured.sort(order), ...rest];
}
