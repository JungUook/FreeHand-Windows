"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs"), os = require("node:os"), path = require("node:path");
const recovery = require("../desktop/recovery");
const root = fs.mkdtempSync(path.join(os.tmpdir(), "freehand-recovery-test-"));
const file = path.join(root, "recovery.json");
try {
  recovery.save(file, { "freehand.drafts": { a: "first", b: "other" }, "freehand.sideWidth": "300" });
  recovery.save(file, { "freehand.drafts": { a: "latest" } });
  recovery.ack(file, { "freehand.drafts": { a: "first", b: "other" }, "freehand.sideWidth": "300" });
  assert.deepEqual(recovery.read(file), { "freehand.drafts": { a: "latest" } });
  recovery.ack(file, { "freehand.drafts": { a: "latest" } });
  assert.deepEqual(recovery.read(file), {});
  assert.throws(() => recovery.save(file, { credentials: "forbidden" }));
  // Windows grants access via the profile directory ACL. Mode bits only report the read-only attribute.
  if (process.platform !== "win32") assert.equal(fs.statSync(file).mode & 0o777, 0o600);
  else {
    const acl = require("node:child_process").execFileSync("powershell.exe", ["-NoProfile", "-Command",
      "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value;" +
      "[IO.File]::GetAccessControl($env:FH_FILE).GetAccessRules($true,$true," +
      "[Security.Principal.SecurityIdentifier]) | ForEach-Object { $_.IdentityReference.Value }"],
      { encoding: "ascii", env: { ...process.env, FH_FILE: file } });
    const [user, ...grants] = acl.trim().split(/\r?\n/);
    assert.ok(grants.includes(user) && grants.includes("S-1-3-4"));
    assert.ok(grants.every(sid => [user, "S-1-3-4", "S-1-5-18", "S-1-5-32-544"].includes(sid)));
  }
  console.log("ok");
} finally { fs.rmSync(root, { recursive: true, force: true }); }
