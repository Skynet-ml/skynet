/** The props that React drew each element under `root` with. A new draw of an element makes new props. */
export function drawnProps(root: Element): Map<Element, unknown> {
  const props = new Map<Element, unknown>();
  for (const element of [root, ...root.querySelectorAll("*")]) {
    const key = Object.keys(element).find((name) => name.startsWith("__reactProps$"));
    if (key) props.set(element, (element as unknown as Record<string, unknown>)[key]);
  }
  return props;
}

/** The tags of the elements under `root` that React drew again since `before`, or that are new. */
export function drawnSince(root: Element, before: Map<Element, unknown>): string[] {
  return [...drawnProps(root)]
    .filter(([element, props]) => before.get(element) !== props)
    .map(([element]) => element.tagName);
}
