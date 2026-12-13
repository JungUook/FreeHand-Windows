// Keep the upstream release identity on macOS and Linux. Only the local Windows build uses a separate NSIS ID.
const { build } = require("../package.json");
const productName = "Freehand Local";
module.exports = process.platform !== "win32" ? build : {
  ...build, productName, appId: "local.freehand.windows",
  extraMetadata: { productName, name: "freehand-local", author: { name: "Freehand Local Build" } },
  win: { ...build.win, artifactName: "Freehand-Local-${version}-windows-${arch}.${ext}" },
};
