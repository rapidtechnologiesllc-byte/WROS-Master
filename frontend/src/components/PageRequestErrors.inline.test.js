// #702 (CEO 2026-12-10): "these errors should be within page like other ones, not look so bad" -- a failed request
// is shown inside the page as a soft notice, not as a solid bar over the header.
import { act } from "react";
import { createRoot } from "react-dom/client";
import PageRequestErrors from "./PageRequestErrors";
import { REQUEST_FAILED_EVENT } from "../services/api/client";

global.IS_REACT_ACT_ENVIRONMENT = true;

jest.mock("react-router-dom", () => ({ useLocation: () => ({ pathname: "/candidates/x" }) }), { virtual: true });

test("a failed request shows inside the page in the notice style, and can be dismissed", () => {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  act(() => root.render(<PageRequestErrors />));
  act(() => {
    window.dispatchEvent(new CustomEvent(REQUEST_FAILED_EVENT, { detail: { message: "Not saved: round not passed" } }));
  });
  const alert = host.querySelector("[role=alert]");
  expect(alert.textContent).toContain("Not saved: round not passed");
  expect(alert.className).toMatch(/rounded-xl/);
  expect(alert.className).toMatch(/bg-red-50/);
  expect(alert.className).not.toMatch(/\bfixed\b/);
  act(() => host.querySelector("[aria-label='Dismiss message']").click());
  expect(host.querySelector("[role=alert]")).toBeNull();
  act(() => root.unmount());
});
