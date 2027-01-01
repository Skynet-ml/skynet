/**
 * Runs one work after the other. T3 replaces a whole entry of its settings, so a read and the write that builds on
 * it must stay together: of two at the same time, the later write removes the change of the other.
 */
export function inOrder(): <T>(work: () => Promise<T>) => Promise<T> {
  let last: Promise<unknown> = Promise.resolve();
  return (work) => {
    const result = last.then(work);
    last = result.catch(() => {});
    return result;
  };
}
