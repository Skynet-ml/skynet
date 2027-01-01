/** Loaded before T3. The computer looks idle, so a busy test machine does not change where T3 starts a chat. */
const os = require("node:os");
const { syncBuiltinESMExports } = require("node:module");

const count = os.cpus().length;
os.cpus = () => Array.from({ length: count }, () => ({ model: "test", speed: 1, times: { user: 0, nice: 0, sys: 0, irq: 0, idle: Date.now() } }));
syncBuiltinESMExports();
