// Prints how many test files `npm run test:unit` runs at the same time.
//
// By default, node runs one file less than the number of CPUs, also when other
// worktrees run their tests. Each file can start a jiti child that needs many
// seconds of CPU, so on a busy machine the children pass their time limits.
import os from "node:os";
import { fileURLToPath } from "node:url";

/**
 * @param {number} cpus The CPUs of the machine.
 * @param {number} load The 1-minute load average.
 * @returns {number} The free CPUs, from 1 to the default of node.
 */
export function boundedConcurrency(cpus, load) {
  return Math.max(1, Math.min(cpus - 1, Math.round(cpus - load)));
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  // A CI job's own setup steps raise the load, so it keeps the default of node.
  const load = process.env.CI ? 0 : os.loadavg()[0];
  console.log(boundedConcurrency(os.availableParallelism(), load));
}
