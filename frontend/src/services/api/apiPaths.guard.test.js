// Every backend route is served under /api/v1. A screen that builds its address from the API base without it
// gets a 404 on every request: document uploads (resume, PAN, Aadhaar, ...) failed this way since August (#691).
const fs = require("fs");
const path = require("path");

// The Microsoft sign-in redirect is the one route the backend also serves at a bare path (app/main.py).
const BARE_ROUTES_ALLOWED = ["/msgraph/auth/signin"];

const sources = (dir) =>
  fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === "node_modules" ? [] : sources(full);
    return /\.(js|jsx)$/.test(entry.name) && !/\.test\.js$/.test(entry.name) ? [full] : [];
  });

test("every address built from the API base includes /api/v1", () => {
  const literal = /\$\{(?:getApiBaseUrl\(\)|API_BASE_URL)\}(\/[^`$"'?]*)/g;
  const wrong = [];
  for (const file of sources(path.join(__dirname, "..", ".."))) {
    for (const [, route] of fs.readFileSync(file, "utf8").matchAll(literal)) {
      if (!route.startsWith("/api/v1") && !BARE_ROUTES_ALLOWED.includes(route)) {
        wrong.push(`${path.relative(process.cwd(), file)}: ${route}`);
      }
    }
  }
  expect(wrong).toEqual([]);
});

test("document uploads go to the /api/v1 documents routes", () => {
  const source = fs.readFileSync(path.join(__dirname, "documents.js"), "utf8");
  expect(source).toMatch(/sendForm\(`\$\{getApiBaseUrl\(\)\}\/api\/v1\$\{path\}`/);
});
