"use client";

import * as React from "react";
import { useSession } from "next-auth/react";
import {
  addProviderKey,
  getProviderKeys,
  reorderProviderKeys,
  saveProviderKey,
  updateProviderKey,
  verifyProviderKey,
  removeProviderKey,
  type ProviderKeyResponse,
  type SaveProviderKeyOptions,
  type UpdateProviderKeyChanges,
} from "@/shared/lib/api";
import { joinInFlight, type KeyStatus, type ProviderKey } from "../lib/byok";
import { invalidateByokModelCatalog } from "@/shared/lib/model-catalog";
import { track, TelemetryEvent } from "@/shared/lib/telemetry";

/** A saved key with its place in the key order. A provider can have many keys. */
export interface ByokKey extends ProviderKey {
  /** True when the key is turned off; runs never use it. */
  disabled: boolean;
  /** Place in the account's key order; runs use the first enabled key of a provider. */
  sortOrder: number;
}

interface ByokContextValue {
  /** Saved keys in key order. A provider can have many keys. */
  keys: ByokKey[];
  /** True while the saved keys are being fetched on mount. */
  loading: boolean;
  /** True when the last fetch of the saved keys failed, so `keys` may be incomplete. */
  failed: boolean;
  /** Fetch the saved keys again, for example to retry after a failed fetch. */
  reload: () => Promise<void>;
  /** Whether "Continue with OpenRouter" is offered (the backend vault is configured). */
  openrouterOAuthAvailable: boolean;
  /** Every saved key of a provider, in key order. */
  keysFor: (provider: string) => ByokKey[];
  /**
   * Save (or rotate) a provider's first active key. The plaintext is sent once to the vault,
   * encrypted at rest, and verified on entry; only the masked tail + verdict
   * come back. `opts` carries an optional custom endpoint / label. Resolves to
   * the saved key's status.
   */
  saveKey: (provider: string, secret: string, opts?: SaveProviderKeyOptions) => Promise<KeyStatus>;
  /** Add one more key; it never replaces a saved key. Resolves to its status. */
  addKey: (provider: string, secret: string, opts?: SaveProviderKeyOptions) => Promise<KeyStatus>;
  /** Change one key by id: its label, on or off, or a new secret. Resolves to its status. */
  updateKey: (id: string, changes: UpdateProviderKeyChanges) => Promise<KeyStatus>;
  /** Put the account's keys in a new order (key ids, first to last). */
  reorderKeys: (ids: string[]) => Promise<void>;
  /** True while a reorder is in flight; another reorder would send a stale id list. */
  reordering: boolean;
  /** Re-run the verify probe against one stored key (by id) and persist the fresh verdict. */
  verifyKey: (id: string) => Promise<KeyStatus>;
  /** Forget one key (by id). */
  removeKey: (id: string) => Promise<void>;
}

const ByokContext = React.createContext<ByokContextValue | null>(null);

/** Map a backend masked-connection response onto the UI's key shape. */
function toProviderKey(r: ProviderKeyResponse): ByokKey {
  return {
    id: r.id,
    provider: r.provider,
    label: r.label ?? null,
    last4: r.last4,
    apiBase: r.api_base ?? null,
    status: r.status,
    addedAt: r.added_at,
    disabled: r.disabled ?? false,
    sortOrder: r.sort_order ?? 0,
  };
}

/** Order keys the way the backend does: by sort order, then by when they were saved. */
function inKeyOrder(keys: ByokKey[]): ByokKey[] {
  return [...keys].sort((a, b) => a.sortOrder - b.sortOrder || a.addedAt.localeCompare(b.addedAt));
}

/** Seed keys from tests or story scenarios may omit the order fields. */
function toByokKey(key: ProviderKey | ByokKey, index: number): ByokKey {
  const k = key as Partial<ByokKey> & ProviderKey;
  return { ...k, disabled: k.disabled ?? false, sortOrder: k.sortOrder ?? index };
}

/** Read the BYOK key store from the nearest ByokKeysProvider. */
export function useByokKeys(): ByokContextValue {
  const ctx = React.useContext(ByokContext);
  if (!ctx) {
    throw new Error("useByokKeys must be used within a ByokKeysProvider");
  }
  return ctx;
}

/**
 * Provide the BYOK provider-key store to the client tree.
 *
 * Backed by the real encrypt-at-rest vault (`/billing/byok/keys`): the saved
 * keys are fetched on mount, and every mutation round-trips to the backend so a
 * secret is never held only in memory — the plaintext is sent once on save,
 * encrypted server-side, and never returned. The context exposes only the
 * masked tail + verification state. Signed-out pages skip the fetch, and if it
 * fails (no backend) the store stays empty so the settings UI still renders its
 * add-a-key rows.
 *
 * Args:
 *   initialKeys: Override the seed keys (tests / story scenarios).
 *   children: App subtree.
 */
export function ByokKeysProvider({
  initialKeys = [],
  children,
}: {
  initialKeys?: Array<ProviderKey | ByokKey>;
  children: React.ReactNode;
}) {
  const [keys, setKeys] = React.useState<ByokKey[]>(() => initialKeys.map(toByokKey));
  const [loading, setLoading] = React.useState(true);
  const [failed, setFailed] = React.useState(false);
  const [openrouterOAuthAvailable, setOpenrouterOAuthAvailable] = React.useState(false);
  const [reordering, setReordering] = React.useState(false);
  // The state updates on the next render; the ref also stops a second click in the same tick.
  const reorderInFlight = React.useRef(false);
  const { status: sessionStatus } = useSession();
  // Bumped when a save, verify, or remove sets the keys: a list fetch that
  // started before then may hold the older server list, so it is dropped.
  const keysGen = React.useRef(0);

  const mounted = React.useRef(true);
  React.useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  // The pending reload, which concurrent reload calls share.
  const reloading = React.useRef<Promise<void> | null>(null);

  const reload = React.useCallback(() => {
    const load = (): Promise<void> => {
      const gen = keysGen.current;
      return getProviderKeys()
        .then((r) => {
          if (!mounted.current) return;
          // A save, verify, or remove set the keys meanwhile, so this result
          // may be older: fetch again. Only a key change starts another fetch.
          if (gen !== keysGen.current) return load();
          setKeys(r.keys.map(toProviderKey));
          setOpenrouterOAuthAvailable(r.openrouter_oauth_available ?? false);
          setFailed(false);
        })
        .catch(() => {
          if (!mounted.current) return;
          if (gen !== keysGen.current) return load();
          setFailed(true);
        });
    };
    return joinInFlight(reloading, load);
  }, []);

  React.useEffect(() => {
    // The vault only answers a signed-in caller; skip it on signed-out pages.
    if (sessionStatus === "loading") return;
    if (sessionStatus === "unauthenticated") {
      setLoading(false);
      return;
    }
    let active = true;
    const gen = keysGen.current;
    getProviderKeys()
      .then((r) => {
        if (!active) return;
        // A save, verify, or remove set the keys meanwhile, so this result may be older: fetch again.
        if (gen !== keysGen.current) return reload();
        setKeys(r.keys.map(toProviderKey));
        setOpenrouterOAuthAvailable(r.openrouter_oauth_available ?? false);
        setFailed(false);
      })
      .catch(() => {
        if (!active) return;
        if (gen !== keysGen.current) return reload();
        // Keep the current keys (no backend), but say the list is not known.
        setFailed(true);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [sessionStatus, reload]);

  const keysFor = React.useCallback(
    (provider: string) => keys.filter((k) => k.provider === provider),
    [keys],
  );

  /**
   * Put one key from a single-key response into the list. Only a reorder
   * changes the order, and a response that started before a reorder or a
   * remove can arrive after it: so a known key keeps its current place, and
   * an update to a key that is gone is dropped instead of adding it back.
   */
  const upsert = React.useCallback(
    (next: ByokKey, mode: "insert" | "update") => {
      keysGen.current += 1;
      invalidateByokModelCatalog();
      setKeys((prev) => {
        const known = prev.find((k) => k.id === next.id);
        if (!known && mode === "update") return prev;
        const merged = known ? { ...next, sortOrder: known.sortOrder } : next;
        return inKeyOrder([...prev.filter((k) => k.id !== next.id), merged]);
      });
      // One key does not make a failed list complete, so fetch the list again.
      if (failed) void reload();
    },
    [failed, reload],
  );

  /**
   * Put a full-list response in place. If another change landed while the
   * request ran, the response may miss it, so fetch the list again instead.
   */
  const replaceAll = React.useCallback(
    (next: ProviderKeyResponse[], startedGen: number) => {
      const stale = keysGen.current !== startedGen;
      keysGen.current += 1;
      invalidateByokModelCatalog();
      if (stale) {
        void reload();
        return;
      }
      setKeys(next.map(toProviderKey));
      setFailed(false);
    },
    [reload],
  );

  const saveKey = React.useCallback(
    async (provider: string, secret: string, opts?: SaveProviderKeyOptions): Promise<KeyStatus> => {
      const saved = await saveProviderKey(provider, secret, opts);
      upsert(toProviderKey(saved), "insert");
      track(TelemetryEvent.ByokKeyAdded, { provider, status: saved.status });
      return saved.status;
    },
    [upsert],
  );

  const addKey = React.useCallback(
    async (provider: string, secret: string, opts?: SaveProviderKeyOptions): Promise<KeyStatus> => {
      const added = await addProviderKey(provider, secret, opts);
      upsert(toProviderKey(added), "insert");
      track(TelemetryEvent.ByokKeyAdded, { provider, status: added.status });
      return added.status;
    },
    [upsert],
  );

  const updateKey = React.useCallback(
    async (id: string, changes: UpdateProviderKeyChanges): Promise<KeyStatus> => {
      const updated = await updateProviderKey(id, changes);
      upsert(toProviderKey(updated), "update");
      return updated.status;
    },
    [upsert],
  );

  const reorderKeys = React.useCallback(
    async (ids: string[]): Promise<void> => {
      if (reorderInFlight.current) return;
      reorderInFlight.current = true;
      setReordering(true);
      const gen = keysGen.current;
      try {
        const ordered = await reorderProviderKeys(ids);
        replaceAll(ordered.keys, gen);
      } catch (err) {
        // The id list may be stale (a key changed in another tab): refresh it,
        // so the next move sends the current keys.
        void reload();
        throw err;
      } finally {
        reorderInFlight.current = false;
        if (mounted.current) setReordering(false);
      }
    },
    [replaceAll, reload],
  );

  const verifyKey = React.useCallback(
    async (id: string): Promise<KeyStatus> => {
      const verified = await verifyProviderKey(id);
      upsert(toProviderKey(verified), "update");
      return verified.status;
    },
    [upsert],
  );

  const removeKey = React.useCallback(
    async (id: string): Promise<void> => {
      const gen = keysGen.current;
      const remaining = await removeProviderKey(id);
      replaceAll(remaining.keys, gen);
    },
    [replaceAll],
  );

  const value = React.useMemo<ByokContextValue>(
    () => ({
      keys,
      loading,
      failed,
      reload,
      openrouterOAuthAvailable,
      keysFor,
      saveKey,
      addKey,
      updateKey,
      reorderKeys,
      reordering,
      verifyKey,
      removeKey,
    }),
    [
      keys,
      loading,
      failed,
      reload,
      openrouterOAuthAvailable,
      keysFor,
      saveKey,
      addKey,
      updateKey,
      reorderKeys,
      reordering,
      verifyKey,
      removeKey,
    ],
  );

  return <ByokContext.Provider value={value}>{children}</ByokContext.Provider>;
}
