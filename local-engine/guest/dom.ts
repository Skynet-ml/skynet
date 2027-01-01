/** Small helpers to build elements. Text goes in only as text, never as HTML. */
type Child = Node | string | null | undefined | false;
type Properties = Record<string, unknown>;

/** Sets a property that the element has, and an attribute otherwise. Functions are listeners: `onclick`. */
export function el<K extends keyof HTMLElementTagNameMap>(tag: K, properties: Properties = {}, ...children: ReadonlyArray<Child>): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(properties)) {
    if (value === undefined) continue;
    if (name in node) (node as unknown as Properties)[name] = value;
    else node.setAttribute(name, String(value));
  }
  node.append(...children.filter((child): child is Node | string => child !== null && child !== undefined && child !== false));
  return node;
}

/** One message in the middle of the page. */
export const notice = (title: string, detail?: string, ...more: ReadonlyArray<Child>) =>
  el("main", { className: "notice" }, el("h1", {}, title), detail && el("p", {}, detail), ...more);
