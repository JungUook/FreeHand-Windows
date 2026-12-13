// A last-mile write-ahead copy for renderer changes made while the local HTTP service is unavailable.
const fs = require("node:fs");
const path = require("node:path");
const allowed = (key) => key.startsWith("freehand.") || ["folded", "next", "noside"].includes(key);
const object = (value) => value && typeof value === "object" && !Array.isArray(value);
function read(file) {
  try { const data = JSON.parse(fs.readFileSync(file, "utf8")); return object(data) ? data : {}; } catch { return {}; }
}
function write(file, data) {
  const encoded = JSON.stringify(data);
  if (Buffer.byteLength(encoded) > 96_000_000) throw new Error("Draft recovery storage exceeds 96 MB");
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = file + "." + require("node:crypto").randomUUID() + ".tmp";
  const descriptor = fs.openSync(tmp, "wx", 0o600);
  try {
    try {
      if (process.platform === "win32") {
        const icacls = path.join(process.env.SystemRoot, "System32", "icacls.exe");
        require("node:child_process").execFileSync(icacls,
          [tmp, "/inheritance:r", "/grant:r", "*S-1-3-4:F", "*S-1-5-18:F", "*S-1-5-32-544:F"],
          { windowsHide: true, stdio: "ignore" });
      }
      fs.writeFileSync(descriptor, encoded);
    } finally { fs.closeSync(descriptor); }
    fs.renameSync(tmp, file);
  } finally { fs.rmSync(tmp, { force: true }); }
}
function save(file, changes) {
  const data = read(file);
  for (const [key, value] of Object.entries(changes)) {
    if (!allowed(key) || key.length > 200) throw new Error("Invalid UI preference key");
    data[key] = object(value) ? { ...(object(data[key]) ? data[key] : {}), ...value } : value;
  }
  write(file, data);
}
function ack(file, changes) {
  const data = read(file);
  for (const [key, value] of Object.entries(changes)) {
    if (object(value) && object(data[key])) {
      for (const [part, entry] of Object.entries(value)) {
        if (JSON.stringify(data[key][part]) === JSON.stringify(entry)) delete data[key][part];
      }
      if (!Object.keys(data[key]).length) delete data[key];
    } else if (data[key] === value) delete data[key];
  }
  write(file, data);
}
module.exports = { read, save, ack };
