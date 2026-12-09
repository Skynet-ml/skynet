/** One agent write: the tick it bumped and the keys it touched. */
export interface AgentPulse {
  tick: number;
  keys: readonly string[];
}

// A consumer applies the log once per render; this only bounds a page that
// stays unmounted while the agent writes.
export const PULSE_LOG_LIMIT = 64;

/**
 * Add one agent write to the log with the next tick.
 *
 * Args:
 *   log: The agent writes, oldest first.
 *   keys: The keys this write touched.
 *
 * Returns:
 *   The new log, at most PULSE_LOG_LIMIT entries long.
 */
export function appendPulse(log: readonly AgentPulse[], keys: readonly string[]): AgentPulse[] {
  const tick = (log.at(-1)?.tick ?? 0) + 1;
  return [...log.slice(-(PULSE_LOG_LIMIT - 1)), { tick, keys }];
}

/**
 * Join the keys of every agent write after a tick.
 *
 * Args:
 *   log: The agent writes, oldest first.
 *   after: The last tick the consumer applied.
 *
 * Returns:
 *   The keys, each once, in the order they were first written.
 */
export function pulseKeysAfter(log: readonly AgentPulse[], after: number): string[] {
  const keys = new Set<string>();
  for (const pulse of log) if (pulse.tick > after) for (const key of pulse.keys) keys.add(key);
  return [...keys];
}
