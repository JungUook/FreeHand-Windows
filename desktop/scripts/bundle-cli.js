// Keep the Unix release builder unchanged. On Windows, invoke uv directly without cmd.exe or WSL.
const { spawnSync } = require("node:child_process");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");

function run(executable, args, options = {}) {
  const result = spawnSync(executable, args, { stdio: "inherit", windowsHide: true, ...options });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(executable + " failed with status " + result.status);
}

if (process.platform !== "win32") {
  run("sh", ["scripts/bundle-cli.sh"]);
} else {
  const cwd = path.resolve(__dirname, "../..");
  const modules = ["freehand", "anthropic", "prompt_toolkit", "rich", "winpty", "copilot", "google.auth"];
  run("uv", ["run", "--locked", "--all-extras", "--with", "pyinstaller", "pyinstaller",
    "--noconfirm", "--clean", "--onedir", "--name", "freehand", "--distpath", "desktop/runtime",
    "--workpath", "desktop/.pyinstaller", "--specpath", "desktop/.pyinstaller",
    ...modules.flatMap((name) => ["--collect-all", name]), "--copy-metadata", "microsoft-copilot-sdk",
    "--hidden-import", "freehand.__main__", "desktop/bundle_entry.py"], { cwd });
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "freehand-build-"));
  try {
    run(path.join(cwd, "desktop/runtime/freehand/freehand.exe"), ["--version"],
      { cwd, env: { ...process.env, FREEHAND_HOME: home } });
  } finally {
    fs.rmSync(home, { recursive: true, force: true });
  }
}
