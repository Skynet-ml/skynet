// Prints how many test files `npm run test:unit` runs at the same time.
//
// By default, node runs one file less than the number of CPUs, also when other
// worktrees run their tests. Many files start a jiti child that needs seconds of
// CPU, so on a busy machine the children pass their time limits.
import os from "node:os";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";

/**
 * @param {number} limit The CPUs that this process can use.
 * @param {number} idle The CPUs of the machine that do nothing.
 * @returns {number} The idle CPUs, from 1 to the default of node.
 */
export function boundedConcurrency(limit, idle) {
  return Math.max(1, Math.min(limit - 1, Math.round(idle)));
}

/**
 * @param {number} ms The time to measure.
 * @returns {Promise<number>} The mean number of idle CPUs in that time.
 */
async function idleCpus(ms) {
  const before = os.cpus();
  await sleep(ms);
  return os.cpus().reduce((sum, { times }, index) => {
    const start = before[index]?.times ?? times;
    const total = Object.values(times).reduce((a, b) => a + b, 0);
    const spent = total - Object.values(start).reduce((a, b) => a + b, 0);
    return sum + (spent > 0 ? (times.idle - start.idle) / spent : 0);
  }, 0);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  // Not the load average: it stays high for minutes after other work ended.
  console.log(boundedConcurrency(os.availableParallelism(), await idleCpus(1000)));
}
