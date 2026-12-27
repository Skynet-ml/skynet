/**
 * Bring-your-own-key (BYOK) provider-key domain model.
 *
 * When an account runs in `byok` token mode, the provider bills model tokens
 * directly to the user's key. Skynet charges no model fee; the balance funds the
 * managed sandbox. A key is saved once per provider, shown only masked
 * afterwards, and carries a verification state so the UI can tell a typo'd
 * key from a working one before a job ever runs.
 *
 * The store is backed by the real encrypt-at-rest vault (`/billing/byok/keys`):
 * the secret is encrypted before it touches the database and verified on entry,
 * so the UI only ever holds the masked tail + verification state — never the
 * plaintext. No React / `next/*` imports so it's safe from server and client.
 */

/** Whether a saved key has been checked against its provider. */
export type KeyStatus = "verified" | "unverified" | "invalid";

/** The user's own OpenAI-compatible endpoint. The backend pins `BYOK_PROVIDERS`, so it is not in it. */
export const CUSTOM_PROVIDER_SLUG = "custom";

/** A provider a user can bring their own key for. */
export interface ByokProviderInfo {
  slug: string;
  label: string;
  /** How its keys start, or an empty string when they have no fixed start. */
  keyPrefix: string;
  /** A real address for the base URL field. */
  baseUrl: string;
}

/** The most characters a masked key shows, so a very long key does not fill the row. */
export const MASKED_KEY_LENGTH = 32;

/** A saved provider connection as the UI sees it — never the secret, only its tail + state. */
export interface ProviderKey {
  /** Stable handle for the connection. */
  id: string;
  /** Matches a `ByokProviderInfo.slug`. */
  provider: string;
  /** Optional user-facing name for the connection. */
  label?: string | null;
  /** Last 4 characters of the secret, for recognition without revealing it. */
  last4: string;
  /** How long the masked key looks. */
  shownLength?: number;
  /** Optional custom endpoint the connection targets. */
  apiBase?: string | null;
  status: KeyStatus;
  /** ISO-8601 instant the key was saved. */
  addedAt: string;
}

/**
 * Names a deleted key while Undo is possible. The JSON import can put a new
 * secret under the id of a saved key, so the last digits tell the two apart.
 */
export function heldKeyId(key: { id: string; last4: string }): string {
  return `key:${key.id}:${key.last4}`;
}

/**
 * Providers offered for BYOK. A key here runs its provider *directly* — the
 * run bridge injects the key + endpoint onto the model, so the provider (not
 * OpenRouter) bills the tokens. Order and slugs mirror the backend
 * `BYOK_PROVIDER_SLUGS` registry exactly (a parity test pins the two); a
 * provider whose LiteLLM prefix differs from its slug is bridged below.
 * `baseUrl` mirrors the provider's address in the backend `UPSTREAMS`.
 */
export const BYOK_PROVIDERS: ByokProviderInfo[] = [
  {
    slug: "openrouter",
    label: "OpenRouter",
    keyPrefix: "sk-or-",
    baseUrl: "https://openrouter.ai/api/v1",
  },
  {
    slug: "openai",
    label: "OpenAI",
    keyPrefix: "sk-",
    baseUrl: "https://api.openai.com/v1",
  },
  {
    slug: "anthropic",
    label: "Anthropic",
    keyPrefix: "sk-ant-",
    baseUrl: "https://api.anthropic.com/v1",
  },
  {
    slug: "google",
    label: "Google Gemini",
    keyPrefix: "AIza",
    baseUrl: "https://generativelanguage.googleapis.com/v1beta/openai",
  },
  {
    slug: "xai",
    label: "SpaceXAI (Grok)",
    keyPrefix: "xai-",
    baseUrl: "https://api.x.ai/v1",
  },
  {
    slug: "groq",
    label: "Groq",
    keyPrefix: "gsk_",
    baseUrl: "https://api.groq.com/openai/v1",
  },
  {
    slug: "deepseek",
    label: "DeepSeek",
    keyPrefix: "sk-",
    baseUrl: "https://api.deepseek.com/v1",
  },
  {
    slug: "together",
    label: "Together AI",
    keyPrefix: "",
    baseUrl: "https://api.together.ai/v1",
  },
  {
    slug: "mistral",
    label: "Mistral",
    keyPrefix: "",
    baseUrl: "https://api.mistral.ai/v1",
  },
  {
    slug: "moonshot",
    label: "Moonshot (Kimi)",
    keyPrefix: "sk-",
    baseUrl: "https://api.moonshot.ai/v1",
  },
  {
    slug: "cohere",
    label: "Cohere",
    keyPrefix: "",
    baseUrl: "https://api.cohere.ai/compatibility/v1",
  },
  {
    slug: "fireworks",
    label: "Fireworks AI",
    keyPrefix: "fw_",
    baseUrl: "https://api.fireworks.ai/inference/v1",
  },
  {
    slug: "cerebras",
    label: "Cerebras",
    keyPrefix: "csk-",
    baseUrl: "https://api.cerebras.ai/v1",
  },
  {
    slug: "novita",
    label: "Novita AI",
    keyPrefix: "sk_",
    baseUrl: "https://api.novita.ai/v3/openai",
  },
  {
    slug: "deepinfra",
    label: "DeepInfra",
    keyPrefix: "",
    baseUrl: "https://api.deepinfra.com/v1/openai",
  },
  {
    slug: "sambanova",
    label: "SambaNova",
    keyPrefix: "",
    baseUrl: "https://api.sambanova.ai/v1",
  },
  {
    slug: "nebius",
    label: "Nebius AI Studio",
    keyPrefix: "",
    baseUrl: "https://api.studio.nebius.ai/v1",
  },
  {
    slug: "minimax",
    label: "MiniMax",
    keyPrefix: "",
    baseUrl: "https://api.minimax.io/v1",
  },
  {
    slug: "zai",
    label: "Z.AI (GLM)",
    keyPrefix: "",
    baseUrl: "https://api.z.ai/api/paas/v4",
  },
  {
    slug: "meta",
    label: "Meta Llama",
    keyPrefix: "",
    baseUrl: "https://api.llama.com/compat/v1",
  },
  {
    slug: "gmi",
    label: "GMI Cloud",
    keyPrefix: "",
    baseUrl: "https://api.gmi-serving.com/v1",
  },
  {
    slug: "crusoe",
    label: "Crusoe",
    keyPrefix: "",
    baseUrl: "https://managed-inference-api-proxy.crusoecloud.com/v1",
  },
  {
    slug: "friendliai",
    label: "FriendliAI",
    keyPrefix: "",
    baseUrl: "https://api.friendli.ai/serverless/v1",
  },
  {
    slug: "morph",
    label: "Morph",
    keyPrefix: "",
    baseUrl: "https://api.morphllm.com/v1",
  },
];

/**
 * Maps a BYOK provider slug to the LiteLLM provider prefix its models carry in
 * the catalog. Only the slugs whose two names differ are listed; every other
 * slug is identity. Mirrors the backend `BYOK_TO_LITELLM_PROVIDER` bridge
 * exactly (a parity test pins the two) so the model picker can narrow the BYOK
 * catalog to the providers the user has actually connected.
 */
const BYOK_TO_LITELLM_PROVIDER: Record<string, string> = {
  google: "gemini",
  together: "together_ai",
  cohere: "cohere_chat",
  fireworks: "fireworks_ai",
  meta: "meta_llama",
};

/** The LiteLLM provider prefix a BYOK provider slug's catalog models carry. */
export function litellmProviderForByok(slug: string): string {
  return BYOK_TO_LITELLM_PROVIDER[slug] ?? slug;
}

/**
 * Run `run` unless an earlier run held in `inFlight` is still pending; then
 * return that pending run. Several mounted model menus retry a failed key
 * list on the same timer, so they share one fetch instead of one each.
 */
export function joinInFlight(
  inFlight: { current: Promise<void> | null },
  run: () => Promise<void>,
): Promise<void> {
  if (inFlight.current) return inFlight.current;
  const pending = run().finally(() => {
    if (inFlight.current === pending) inFlight.current = null;
  });
  inFlight.current = pending;
  return pending;
}

/** The key fields that decide which key a run uses (SKY-958). */
interface OrderedKey {
  id: string;
  provider: string;
  disabled: boolean;
}

/**
 * The key a run uses for each provider: the first enabled key in key order.
 * `keys` must already be in key order.
 */
export function runKeysByProvider<K extends OrderedKey>(keys: K[]): K[] {
  const runKeys = new Map<string, K>();
  for (const k of keys) if (!k.disabled && !runKeys.has(k.provider)) runKeys.set(k.provider, k);
  return [...runKeys.values()];
}
