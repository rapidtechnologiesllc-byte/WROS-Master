// App-wide soft refresh: a click anywhere, and every saved change, asks the open screens to reload their data in
// the background. A screen keeps what it shows until the new data arrives (no spinner, no cleared form), so the
// user always sees the latest data without losing what they are typing.
import { useEffect, useRef } from "react";

const EVENT = "hrms:soft-refresh";
const SELECTOR = 'button, a, [role="button"], [role="tab"], [role="option"], input[type="checkbox"], input[type="radio"], select';
let timer = null;

// Asks every subscribed screen to refresh. Several requests in a short time become one refresh.
export function requestSoftRefresh(delay = 300) {
  clearTimeout(timer);
  timer = setTimeout(() => window.dispatchEvent(new Event(EVENT)), delay);
}

// Runs load() on every soft refresh. load should fetch and update data only (silently), never reset form input.
export function useSoftRefresh(load) {
  const latest = useRef(load);
  latest.current = load;
  useEffect(() => {
    const onRefresh = () => {
      Promise.resolve()
        .then(() => latest.current?.())
        .catch((err) => console.error("[SoftRefresh] refresh failed", err));
    };
    window.addEventListener(EVENT, onRefresh);
    return () => window.removeEventListener(EVENT, onRefresh);
  }, []);
}

// Every click on a control asks for a refresh. Installed once by the app shell.
export function installClickRefresh() {
  const onClick = (event) => {
    const control = event.target?.closest?.(SELECTOR);
    if (control && !control.disabled) requestSoftRefresh(400);
  };
  document.addEventListener("click", onClick, true);
  return () => document.removeEventListener("click", onClick, true);
}

// A saved change (any non-GET request that succeeded) refreshes the screens once it has landed.
export function afterWrite(method, response) {
  if (response?.ok && method && method.toUpperCase() !== "GET") requestSoftRefresh(300);
}
