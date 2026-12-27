// Smoke test: renders App (every tab view), LiveOpsConsole (logged-out & malformed API data),
// and ErrorBoundary fallback using esbuild + ReactDOMServer (no extra npm packages needed).
import assert from "node:assert/strict";
import { build } from "esbuild";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { fileURLToPath } from "node:url";
import path from "node:path";
import fs from "node:fs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendDir = path.resolve(__dirname, "..");
const outDir = path.join(__dirname, ".tmp-bundle");
fs.mkdirSync(outDir, { recursive: true });

try {
  await build({
    entryPoints: [
      path.join(frontendDir, "src/App.jsx"),
      path.join(frontendDir, "src/components/LiveOpsConsole.jsx"),
      path.join(frontendDir, "src/components/ErrorBoundary.jsx"),
    ],
    bundle: true,
    platform: "node",
    format: "esm",
    outdir: outDir,
    packages: "external",
    jsx: "automatic",
    define: {
      "import.meta.env": JSON.stringify({ VITE_API_BASE_URL: "https://example.test" }),
    },
  });

  const { default: App } = await import(`file://${path.join(outDir, "App.js").replace(/\\/g, "/")}`);
  const { default: LiveOpsConsole, normalizeArray } = await import(
    `file://${path.join(outDir, "components/LiveOpsConsole.js").replace(/\\/g, "/")}`
  );
  const { default: ErrorBoundary } = await import(
    `file://${path.join(outDir, "components/ErrorBoundary.js").replace(/\\/g, "/")}`
  );

  // 1. Default App renders cleanly
  const appHtml = renderToStaticMarkup(React.createElement(App));
  assert.ok(appHtml.includes("Executive Overview (Dataset)"), "Overview tab missing");
  assert.ok(appHtml.includes("Live Desk Console"), "Live Desk tab missing");
  assert.ok(appHtml.includes("Safety Simulator (Local)"), "Safety Simulator tab missing");
  assert.ok(appHtml.includes("Unit Economics (Estimates)"), "Unit Economics tab missing");

  // 2. LiveOpsConsole renders logged-out login gate in both light & dark mode (zero crashes)
  const lightDesk = renderToStaticMarkup(React.createElement(LiveOpsConsole, { dark: false }));
  const darkDesk = renderToStaticMarkup(React.createElement(LiveOpsConsole, { dark: true }));
  assert.ok(lightDesk.includes("Gurugram NDR Desk Login"), "Login gate missing in light mode");
  assert.ok(darkDesk.includes("Gurugram NDR Desk Login"), "Login gate missing in dark mode");

  // 3. normalizeArray protects against null / object / string / number API payloads
  assert.deepEqual(normalizeArray(null), []);
  assert.deepEqual(normalizeArray(undefined), []);
  assert.deepEqual(normalizeArray("not-an-array"), []);
  assert.deepEqual(normalizeArray({ items: [] }), []);
  assert.deepEqual(normalizeArray([1, 2]), [1, 2]);

  // 4. ErrorBoundary catches throwing children and renders visible alert instead of blank page
  const boundary = new ErrorBoundary({ name: "desk", darkMode: false });
  const derived = ErrorBoundary.getDerivedStateFromError(new Error("boom"));
  boundary.state = derived;
  const errHtml = renderToStaticMarkup(boundary.render());
  assert.ok(errHtml.includes("Something went wrong in desk"), "ErrorBoundary fallback title missing");
  assert.ok(errHtml.includes("boom"), "ErrorBoundary message missing");

  // 5. Verify App.jsx does not reference undefined `dark` variable on LiveOpsConsole
  const appSrc = fs.readFileSync(path.join(frontendDir, "src/App.jsx"), "utf8");
  assert.ok(!appSrc.includes("dark={dark}"), "Found undefined dark={dark} prop in App.jsx!");
  assert.ok(appSrc.includes("<LiveOpsConsole dark={darkMode} />"), "LiveOpsConsole must receive darkMode");

  console.log("SMOKE_TESTS_PASSED=5/5");
} finally {
  fs.rmSync(outDir, { recursive: true, force: true });
}
