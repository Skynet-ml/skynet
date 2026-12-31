import * as React from "react";

const KEY = "skynet.load-balancing";
const EVENT = "skynet:load-balancing";
/** The id of this computer among the weights. */
export const HERE = "here";
/** T3's levels: how much a computer counts when a chat goes to the least busy one. */
export const WEIGHTS = { prefer: 100, normal: 50, less: 25, never: 0 } as const;

const LEVELS: readonly number[] = Object.values(WEIGHTS);

/** By the id of a linked computer, or `here`. A computer without an entry is `normal`. */
export type Weights = Readonly<Record<string, number>>;

export interface Balancing {
  /** A new chat goes to the least busy computer. It is off until the user turns it on. */
  enabled: boolean;
  weights: Weights;
}

function read(): Balancing {
  try {
    const value = JSON.parse(localStorage.getItem(KEY) ?? "{}") as { enabled?: unknown; weights?: object } | null;
    const weights = Object.entries(value?.weights ?? {}).filter(([, weight]) => LEVELS.includes(weight as number));
    return { enabled: value?.enabled === true, weights: Object.fromEntries(weights) };
  } catch {
    return { enabled: false, weights: {} };
  }
}

/** Where new chats start. This app keeps it in the browser storage, as T3's own app does. */
export function useBalancing() {
  const [balancing, setBalancing] = React.useState(read);
  React.useEffect(() => {
    const follow = (event: Event) => setBalancing((event as CustomEvent<Balancing>).detail);
    window.addEventListener(EVENT, follow);
    return () => window.removeEventListener(EVENT, follow);
  }, []);
  const change = (patch: Partial<Balancing>) => {
    const next = { ...balancing, ...patch };
    window.dispatchEvent(new CustomEvent(EVENT, { detail: next }));
    try {
      localStorage.setItem(KEY, JSON.stringify(next));
    } catch {
      // Without storage the pick holds until the settings close.
    }
  };
  return [balancing, change] as const;
}
