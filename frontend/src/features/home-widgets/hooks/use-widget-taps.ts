import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { HomeWidget, HomeWidgetEdit } from "@/features/local-engine/types";

type Elements = HomeWidget["elements"];

interface Tap {
  id: number;
  widgetId: string;
  edit: HomeWidgetEdit;
  /** The engine took it. The next list of widgets has it. */
  saved: boolean;
}

const sameSpot = (one: HomeWidgetEdit, other: HomeWidgetEdit) =>
  one.type === other.type &&
  one.element === other.element &&
  (one.type !== "item" || other.type !== "item" || one.item === other.item);

/** The elements with a tap in them. A tap on something that an agent moved or renamed changes nothing. */
function withTap(elements: Elements, { edit }: Tap): Elements {
  return elements.map((element, at) => {
    if (at !== edit.element) return element;
    if (edit.type === "counter")
      return element.type === "counter" && element.label === edit.label ? { ...element, value: edit.value } : element;
    if (element.type !== "list") return element;
    return {
      ...element,
      items: element.items.map((item, place) =>
        place === edit.item && item.text === edit.text ? { ...item, done: edit.done } : item,
      ),
    };
  });
}

/** Shows a tap at once and saves it. A tap that is not saved goes back, and `onLost` tells why. */
export function useWidgetTaps(onLost: (reason: "moved" | "failed") => void) {
  const [taps, setTaps] = React.useState<Tap[]>([]);
  const last = React.useRef(0);
  // One at a time: two quick taps on a counter must arrive in their order.
  const queue = React.useRef<Promise<void>>(Promise.resolve());

  const edit = (widgetId: string, next: HomeWidgetEdit) => {
    const id = ++last.current;
    const drop = () => setTaps((now) => now.filter((tap) => tap.id !== id));
    setTaps((now) => [
      ...now.filter((tap) => tap.widgetId !== widgetId || !sameSpot(tap.edit, next)),
      { id, widgetId, edit: next, saved: false },
    ]);
    queue.current = queue.current.then(async () => {
      try {
        if (await engineCall<boolean>("homeWidgets", "edit", widgetId, next)) {
          setTaps((now) => now.map((tap) => (tap.id === id ? { ...tap, saved: true } : tap)));
          return;
        }
        drop();
        onLost("moved");
      } catch {
        drop();
        onLost("failed");
      }
    });
  };

  return {
    edit,
    /** The elements as the user left them. */
    apply: (widgetId: string, elements: Elements) =>
      taps.filter((tap) => tap.widgetId === widgetId).reduce(withTap, elements),
    /** A new list of widgets came: it has each saved tap. */
    settle: React.useCallback(() => setTaps((now) => now.filter((tap) => !tap.saved)), []),
  };
}
