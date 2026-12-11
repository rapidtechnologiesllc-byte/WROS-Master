// Screens are loaded on first use, from files named by build (CEO 2026-12-10, #711). Each deploy replaces those
// files, so a tab opened before a deploy asks for a file that is gone: the server answers with the app's page, and
// the screen fails to load. That tab can only recover by loading the new version, so it reloads itself, once a
// minute at most, so a file that is genuinely broken can't loop the page.
import { lazy } from "react";

const RELOADED_AT = "wros_reloaded_for_new_version_at";
const ONE_MINUTE = 60 * 1000;

export const isStaleVersionError = (error) =>
  Boolean(error) && (error.name === "ChunkLoadError"
    || /Loading (CSS )?chunk [\w-]+ failed|Failed to fetch dynamically imported module|Importing a module script failed/i
      .test(String(error.message || "")));

// true when this tab already reloaded for a new version in the last minute
export const reloadedRecently = (now = Date.now(), storage = window.sessionStorage) =>
  now - Number(storage.getItem(RELOADED_AT) || 0) < ONE_MINUTE;

export const reloadForNewVersion = (now = Date.now(), storage = window.sessionStorage, page = window.location) => {
  storage.setItem(RELOADED_AT, String(now));
  page.reload();
};

export default function lazyScreen(load) {
  return lazy(() =>
    load().catch((error) => {
      if (isStaleVersionError(error) && !reloadedRecently()) {
        reloadForNewVersion();
        return new Promise(() => {}); // the page is reloading: render nothing until it does
      }
      throw error; // ScreenErrorBoundary shows it, with Reload for a version error
    }),
  );
}
