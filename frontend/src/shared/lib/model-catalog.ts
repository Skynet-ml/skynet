import type { CatalogModel, ModelCatalogResponse } from "@/shared/types/api";
import {
  fetchWithAuthRetry,
  getByokModels,
  getHostedModels,
  hostedRunsAvailable,
} from "@/shared/lib/api";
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

/**
 * The supported catalog without the Mac's custom-endpoint rows. Their ids
 * name their key (`<provider>::<model>`), and only the chat menu runs them;
 * a run refuses them, so the run picker must not offer them.
 */
function supportedByokCatalog(catalog: ModelCatalogResponse): ModelCatalogResponse {
  return {
    ...catalog,
    models: catalog.models.filter(
      (m) => !m.byok_provider || !m.value.startsWith(`${m.byok_provider}::`),
    ),
  };
}

// The backend measures model speeds in the background after its first
// /models request, so the first answer after a backend start has none. One
// later fetch picks them up; the details tip reads the cache when it opens.
const SPEED_REFETCH_MS = 8000;

function refetchForSpeeds(catalog: ModelCatalogResponse, refetch: () => Promise<void>): void {
  const managed = catalog.models.filter((m) => m.value.startsWith("openrouter/"));
  if (managed.length === 0 || managed.some((m) => m.throughput_tps)) return;
  setTimeout(() => void refetch().catch(() => undefined), SPEED_REFETCH_MS);
}

/** The newest cached entry for `value`, from the web catalog first, then the local one. */
export function latestCatalogModel(value: string): CatalogModel | undefined {
  return (
    _hostedCache?.models.find((m) => m.value === value) ??
    _cache?.models.find((m) => m.value === value)
  );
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
      _cache = parsed.data;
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
          _cache = data;
          try {
            localStorage.setItem(LS_KEY, JSON.stringify({ data, ts: Date.now() }));
          } catch {}
          refetchForSpeeds(_cache, async () => {
            const again = await fetch(`${apiBase()}/models`);
            const fresh: unknown = again.ok ? await again.json() : null;
            if (!isModelCatalogResponse(fresh)) return;
            _cache = fresh;
            try {
              localStorage.setItem(LS_KEY, JSON.stringify({ data: fresh, ts: Date.now() }));
            } catch {}
          });
          return data;
        } catch {
          if (_cache) return _cache;
          _cache = EMPTY_CATALOG;
          return EMPTY_CATALOG;
        }
      })();

/** A tier's lowest and highest price, as multiples of the model's standard price. */
export type PriceRange = readonly [number, number];

export interface ModelFastMode {
  fast: boolean;
  ultrafast: boolean;
  fastPrice: PriceRange | null;
  ultrafastPrice: PriceRange | null;
}

const priceRange = (value: unknown): PriceRange | null =>
  Array.isArray(value) && value.length === 2 && value.every((n) => typeof n === "number" && n > 0)
    ? [value[0], value[1]]
    : null;

/** Check live priority and Ultrafast support and prices for the selected OpenRouter model. */
export async function getModelFastMode(model: string): Promise<ModelFastMode> {
  const res = await fetchWithAuthRetry(
    `${apiBase()}/models/fast-mode?model=${encodeURIComponent(model)}`,
    {},
  );
  if (!res.ok) return { fast: false, ultrafast: false, fastPrice: null, ultrafastPrice: null };
  const data: unknown = await res.json();
  const flags = data && typeof data === "object" ? (data as Record<string, unknown>) : {};
  return {
    fast: flags.supports_fast === true,
    ultrafast: flags.supports_ultrafast === true,
    fastPrice: priceRange(flags.fast_price_range),
    ultrafastPrice: priceRange(flags.ultrafast_price_range),
  };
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
      _hostedCache = data;
      refetchForSpeeds(_hostedCache, async () => {
        const fresh: unknown = await getHostedModels();
        if (isModelCatalogResponse(fresh)) _hostedCache = fresh;
      });
      return data;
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

/**
 * Whether a hosted chat's pick runs on a saved key of the person who sends the
 * message: a `<provider>::<model>` id. The server never runs one on credit.
 */
export function isSavedKeyPick(pick: string | null | undefined): pick is string {
  return !!pick && pick.includes("::");
}

/**
 * The rows of the saved keys for a hosted chat. A key can list a model that
 * credit also runs, so each row's id names its key, as the desktop app's do. A
 * custom endpoint's row has such an id already.
 */
export function savedKeyRows(catalog: ModelCatalogResponse): CatalogModel[] {
  return catalog.models
    .filter((m) => m.available && !!m.byok_provider)
    .map((m) => ({
      ...m,
      value: m.value.startsWith(`${m.byok_provider}::`) ? m.value : `${m.byok_provider}::${m.value}`,
      featured: false,
      is_default: false,
    }));
}

/** Load the saved keys' catalog for a hosted chat, with the models of custom endpoints. */
export async function getChatKeyCatalog(): Promise<ModelCatalogResponse> {
  const data: unknown = await getByokModels(undefined, true);
  if (!isModelCatalogResponse(data)) throw new Error("Invalid BYOK catalog response");
  return data;
}

/**
 * The saved-key pick of a stored chat: the model of its last reply that names
 * one, when that is a key's model; else null.
 */
export function storedKeyPick(
  messages: ReadonlyArray<{ role: string; model?: string | null }>,
): string | null {
  const last = [...messages].reverse().find((m) => m.role === "assistant" && m.model)?.model;
  return isSavedKeyPick(last) ? last : null;
}

/** The chat on screen, the pick it opened with, and whether its stored pick was read. */
export interface OpenedChat {
  id: string;
  model: string | null;
  settled: boolean;
}

/**
 * Read a chat's stored key pick once each time the chat opens.
 *
 * Args:
 *   opened: The result of the call before, or null.
 *   id: The chat on screen.
 *   model: The pick on screen.
 *   messages: The chat's messages; empty while they load.
 *
 * Returns:
 *   The chat to pass to the next call, and the pick to put on screen, or null
 *   to keep the one there. A pick that the user made while the messages loaded stays.
 */
export function openedChatPick(
  opened: OpenedChat | null,
  id: string,
  model: string | null,
  messages: ReadonlyArray<{ role: string; model?: string | null }>,
): { opened: OpenedChat; pick: string | null } {
  const chat = opened?.id === id ? opened : { id, model, settled: false };
  if (chat.settled || !messages.length) return { opened: chat, pick: null };
  const stored = model === chat.model ? storedKeyPick(messages) : null;
  return { opened: { ...chat, settled: true }, pick: stored === model ? null : stored };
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
      _hostedByokCache = data;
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
