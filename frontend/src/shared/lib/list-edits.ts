import * as React from "react";

/** One change of one row, shown before the server answers. */
interface ListEdit<Patch> {
  id: string;
  patch: Partial<Patch>;
  saved: boolean;
}

/** The changes the server had saved before a list read started; that read's rows hold them. */
export type EditsInRows = ReadonlySet<unknown>;
export const NO_EDITS_IN_ROWS: EditsInRows = new Set();

/** What the server did with a change. */
interface SaveResult<Patch> {
  /** The saved values, when they can differ from the ones asked for. */
  patch?: Partial<Patch>;
  /** The rows the server did not change. */
  skipped?: readonly string[];
}

/**
 * Hold the changes of one kind of list row that the server has not confirmed yet.
 *
 * A change is laid over the rows and never written into them, so:
 * - a list read that started before the save cannot take a change back, and a
 *   read that started after it ends the change;
 * - a failed save takes back only its own change and shows the server's newest row.
 *
 * Every list of the same rows shares one holder, so all of them change at once.
 */
export function createListEdits<Patch extends object>() {
  let edits: ReadonlyArray<ListEdit<Patch>> = [];
  const listeners = new Set<() => void>();
  // Each row's last save. The next one waits for it, so they reach the server in the user's order.
  const saves = new Map<string, Promise<unknown>>();

  const publish = (next: ReadonlyArray<ListEdit<Patch>>) => {
    edits = next;
    for (const listener of listeners) listener();
  };
  const subscribe = (listener: () => void) => {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  };
  const now = () => edits;

  /** Call it when a list read starts, and keep the answer with the rows of that read. */
  const savedNow = (): EditsInRows => new Set(edits.filter((edit) => edit.saved));

  /** The rows with every change they do not hold yet. `idOf` gives null for a row that cannot change. */
  const show = <Row extends object>(
    rows: Row[],
    inRows: EditsInRows,
    idOf: (row: Row) => string | null,
  ): Row[] => {
    const open = edits.filter((edit) => !inRows.has(edit));
    if (open.length === 0) return rows;
    return rows.map((row) => {
      const id = idOf(row);
      const own = open.filter((edit) => edit.id === id);
      return own.length ? Object.assign({}, row, ...own.map((edit) => edit.patch)) : row;
    });
  };

  /**
   * Show a change at once, then save it.
   *
   * Args:
   *   ids: The rows to change.
   *   patch: The new values.
   *   save: Sends the change.
   *
   * Returns:
   *   When the save is done. A failed save takes the change back and rejects.
   */
  const change = async (
    ids: readonly string[],
    patch: Partial<Patch>,
    save: () => Promise<SaveResult<Patch> | void>,
  ): Promise<void> => {
    const own = new Set<ListEdit<Patch>>(ids.map((id) => ({ id, patch, saved: false })));
    publish([...edits, ...own]);
    const sent = Promise.all(ids.map((id) => saves.get(id))).then(save);
    const settled = sent.catch(() => undefined);
    for (const id of ids) saves.set(id, settled);
    try {
      const result = await sent;
      const skipped = new Set(result?.skipped);
      for (const edit of own) {
        edit.saved = true;
        if (result?.patch) edit.patch = result.patch;
      }
      publish(edits.filter((edit) => !own.has(edit) || !skipped.has(edit.id)));
    } catch (error) {
      publish(edits.filter((edit) => !own.has(edit)));
      throw error;
    } finally {
      for (const id of ids) if (saves.get(id) === settled) saves.delete(id);
    }
  };

  /** Draw the list again when a change comes or goes; the value is only a memo key. */
  const useEdits = () => React.useSyncExternalStore(subscribe, now, now);

  return { change, savedNow, show, useEdits };
}

/** Names and pins of runs, for the sidebar and the dashboard. */
export const runEdits = createListEdits<{ name: string | null; pinned: boolean }>();
/** Titles and pins of chats, for the sidebar and the chat panel. */
export const chatEdits = createListEdits<{ title: string; pinned: boolean }>();
/** Names of library datasets. */
export const datasetEdits = createListEdits<{ name: string; updated_at: string }>();
/** Titles of artifacts and of saved UIs. */
export const artifactEdits = createListEdits<{ title: string; updated_at: string }>();

/** The id under which a run changes; a hosted run has no row actions. */
export function runEditId(run: { optimization_id: string; source?: string }): string | null {
  return run.source === "hosted" ? null : run.optimization_id;
}
