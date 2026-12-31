"use client";

import * as React from "react";
import { PROVIDERS_CHANGED_EVENT } from "../lib/add-provider";
import { DEFAULT_MODEL_EVENT, readDefaultModel } from "../lib/engine-default-model";

/** The default model of new chats; null when there is none, and undefined until the engine answers. */
export function useDefaultModel(): string | null | undefined {
  const [model, setModel] = React.useState<string | null>();
  React.useEffect(() => {
    let last = 0;
    const load = () => {
      const turn = ++last;
      readDefaultModel().then(
        (next) => turn === last && setModel(next),
        // A new chat then keeps the last pick, as with no default.
        () => turn === last && setModel((known) => known ?? null),
      );
    };
    load();
    const events = [DEFAULT_MODEL_EVENT, PROVIDERS_CHANGED_EVENT];
    events.forEach((name) => window.addEventListener(name, load));
    return () => {
      last = -1;
      events.forEach((name) => window.removeEventListener(name, load));
    };
  }, []);
  return model;
}
