const { spawnSync } = require("node:child_process");
const result = spawnSync(require("electron"), ["."], { stdio: "inherit", windowsHide: true, timeout: 90000,
  env: { ...process.env, FREEHAND_DESKTOP_SMOKE: "1" } });
if (result.error) throw result.error;
process.exit(result.status ?? 1);
