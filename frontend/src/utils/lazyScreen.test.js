import { act, Suspense } from "react";
import { createRoot } from "react-dom/client";
import lazyScreen, { isStaleVersionError, reloadedRecently, reloadForNewVersion } from "./lazyScreen";
import ScreenErrorBoundary from "../components/ScreenErrorBoundary";

global.IS_REACT_ACT_ENVIRONMENT = true;
const chunkError = () => Object.assign(new Error("Loading chunk 1973 failed. (error: https://x/static/js/1973.f126dcf6.chunk.js)"),
  { name: "ChunkLoadError" });

const memory = () => {
  const data = {};
  return { getItem: (k) => data[k] ?? null, setItem: (k, v) => { data[k] = v; } };
};

test("a missing screen file is a version error; other failures are not", () => {
  expect(isStaleVersionError(chunkError())).toBe(true);
  expect(isStaleVersionError(new Error("Failed to fetch dynamically imported module: /x.js"))).toBe(true);
  expect(isStaleVersionError(new TypeError("Cannot read properties of undefined (reading 'map')"))).toBe(false);
});

test("the tab reloads for a new version at most once a minute", () => {
  const storage = memory();
  const page = { reload: jest.fn() };
  expect(reloadedRecently(1_000_000, storage)).toBe(false);
  reloadForNewVersion(1_000_000, storage, page);
  expect(page.reload).toHaveBeenCalledTimes(1);
  expect(reloadedRecently(1_030_000, storage)).toBe(true);
  expect(reloadedRecently(1_061_000, storage)).toBe(false);
});

const renderScreen = async (Screen) => {
  const host = document.createElement("div");
  const root = createRoot(host);
  jest.spyOn(console, "error").mockImplementation(() => {});
  await act(async () => root.render(
    <ScreenErrorBoundary resetKey="/x"><Suspense fallback="loading"><Screen /></Suspense></ScreenErrorBoundary>));
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  console.error.mockRestore();
  return { host, root };
};

test("a version error already reloaded for says so, with Reload, instead of looping", async () => {
  window.sessionStorage.setItem("wros_reloaded_for_new_version_at", String(Date.now()));
  const Screen = lazyScreen(() => Promise.reject(chunkError()));
  const { host, root } = await renderScreen(Screen);
  expect(host.querySelector("h2").textContent).toBe("A newer version of WROS is out");
  expect(host.querySelector("button").textContent).toBe("Reload");
  act(() => root.unmount());
});

test("any other failure shows what failed, with Try again", async () => {
  const Broken = () => { throw new TypeError("Cannot read properties of undefined (reading 'map')"); };
  const { host, root } = await renderScreen(Broken);
  expect(host.querySelector("h2").textContent).toBe("This screen could not be shown");
  expect(host.textContent).toContain("What failed: Cannot read properties of undefined (reading 'map')");
  expect(host.querySelector("button").textContent).toBe("Try again");
  act(() => root.unmount());
});
