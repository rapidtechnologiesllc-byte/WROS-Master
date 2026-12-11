// #699 (CEO 2026-12-10): "still no page warning or error message" -- the page-level banner and every pop-up form
// were both z-50, so an open form's overlay covered the error it caused. The banner must sit above every layer.
const fs = require("fs");
const path = require("path");

const sources = (dir) =>
  fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return sources(full);
    return /\.(js|jsx)$/.test(entry.name) && !/\.test\.js$/.test(entry.name) ? [full] : [];
  });

const layer = (cls) => Number(cls.replace(/^z-\[?/, "").replace(/\]$/, ""));

test("the page-level error banner is above every pop-up, overlay and menu", () => {
  const banner = fs.readFileSync(path.join(__dirname, "ScreenLevelBanner.js"), "utf8");
  const own = layer(banner.match(/fixed top-16[^`"]*?(z-\[?\d+\]?)/)[1]);
  const others = sources(path.join(__dirname, ".."))
    .filter((file) => !file.endsWith("ScreenLevelBanner.js"))
    .flatMap((file) => fs.readFileSync(file, "utf8").match(/\bz-\[?\d+\]?/g) || [])
    .map(layer);
  expect(own).toBeGreaterThan(Math.max(...others));
});
